"""造测试数据：集群快照 + 一天的负载。

规模：白天峰值 ~260-280 台节点 / 3000+ 容器，夜间回落到 ~25 台通用节点。
专门造 6 类挡住缩容的场景（共 31 台，含混合原因），并记录每台的真值原因：
  blk-local-*    本机磁盘未标可驱逐（4 台是可丢弃缓存，2 台是关键数据）
  blk-orphan-*   容器无控制器
  blk-pdb-*      PDB minAvailable=副本数，一个都不能动
  blk-affinity-* 亲和条件只匹配本机
  blk-batch-*    批处理小容器不断调度上来，空闲计时总被打断
  blk-decoy-*    诱饵：看着能缩，但反亲和互斥 + 只能落 nvme 机型，搬不走
  blk-mixed-*    混合：孤儿容器 + 本机磁盘缓存同时挡住
所有专用节点带污点，普通容器不会调度上去，保证真值可控。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .engine import Cluster, schedule
from .models import Deployment, Mods, Pod

# 名称前缀, 部署数, 夜间副本, 白天副本, cpu(核), mem(GiB)
DEP_SPECS = [
    ("web",     6, 20, 135, 0.5, 1.0),
    ("api",    10, 10,  80, 0.5, 2.0),
    ("worker",  8,  6,  50, 0.5, 1.5),
    ("cache",   6,  6,  35, 0.5, 2.0),
    ("sidecar", 8, 12,  85, 0.2, 0.4),
    ("compute", 6,  0,  35, 2.0, 4.0),   # 只在白天跑的计算任务
]

TEAMS = ["payments", "search", "ads", "rec", "data", "growth"]

NIGHT_CPU = sum(c * n * cpu for _, c, n, _, cpu, _ in DEP_SPECS)


@dataclass
class Built:
    cluster: Cluster
    deployments: list
    batch_nodes: list
    ground_truth: dict      # 节点名 -> {原因: [容器名]}


def build(mods: Mods) -> Built:
    cluster = Cluster()
    ground_truth: dict[str, dict] = {}

    def blk(name, type_name="m5.2xlarge", labels=None):
        return cluster.new_node(type_name, 0, labels=labels,
                                tainted_blocked=True, name=name)

    def pin(node, pod):
        node.add(pod)
        pod.node = node
        return pod

    # ---- 1. 本机磁盘：4 台可丢弃缓存(search) + 2 台关键数据(payments) ----
    for i in range(6):
        node = blk(f"blk-local-{i}")
        critical = i >= 4
        pod = Pod(name=(f"ledger-store-{i-4}" if critical else f"cache-store-{i}"),
                  team=("payments" if critical else "search"),
                  cpu=0.4, mem=0.8, controller="statefulset",
                  local_storage=True,
                  safe_to_evict=mods.annotate_cache and not critical,
                  evictable_cache=not critical, tolerate_blocked=True)
        pin(node, pod)
        ground_truth[node.name] = {"local_storage": [pod.name]}

    # ---- 2. 孤儿容器（手动创建、无控制器）----
    for i in range(4):
        node = blk(f"blk-orphan-{i}")
        pod = Pod(name=f"adhoc-job-{i}", team="data", cpu=0.3, mem=0.6,
                  controller=("replicaset-adopted" if mods.adopt_orphans else None),
                  safe_to_evict=mods.adopt_orphans, tolerate_blocked=True)
        pin(node, pod)
        ground_truth[node.name] = {"no_controller": [pod.name]}

    # ---- 3. PDB：payments-api 3 副本，minAvailable=3 ----
    cluster.pdbs["payments-api-pdb"] = {
        "deployment": "payments-api",
        "min_available": 2 if mods.relax_pdb else 3,
    }
    for i in range(3):
        node = blk(f"blk-pdb-{i}", labels={"pool": "pdb"})
        pod = Pod(name=f"payments-api-{i}", team="payments", cpu=0.2, mem=0.5,
                  controller="deployment", deployment="payments-api",
                  pdb="payments-api-pdb",
                  node_selector={"pool": "pdb"}, tolerate_blocked=True)
        pin(node, pod)
        cluster.dep_pods["payments-api"].append(pod)
        ground_truth[node.name] = {"pdb": [pod.name]}

    # ---- 4. 亲和独占：每个容器绑死一台节点 ----
    for i in range(4):
        node = blk(f"blk-affinity-{i}",
                   labels={"dedicated": f"blk-affinity-{i}", "affinity-pool": "true"})
        selector = ({"affinity-pool": "true"} if mods.pool_affinity
                    else {"dedicated": f"blk-affinity-{i}"})
        pod = Pod(name=f"ads-exclusive-{i}", team="ads", cpu=0.3, mem=0.6,
                  controller="deployment", node_selector=selector, tolerate_blocked=True)
        pin(node, pod)
        ground_truth[node.name] = {"affinity_pinned": [pod.name]}

    # ---- 5. 批处理节点：小容器不断调度上来，空闲计时被打断 ----
    batch_nodes = [blk(f"blk-batch-{i}", labels={"pool": "batch"}) for i in range(5)]
    for node in batch_nodes:
        ground_truth[node.name] = {"churn": []}

    # ---- 6. 诱饵：反亲和互斥 + 只能落 nvme 大机型，看着能缩但搬不走 ----
    for i in range(6):
        node = blk(f"blk-decoy-{i}", type_name="r5.4xlarge", labels={"disk": "nvme"})
        pod = Pod(name=f"rec-embedding-{i}", team="rec", cpu=2.0, mem=30.0,
                  controller="deployment", node_selector={"disk": "nvme"},
                  anti_affinity_group=(None if mods.soften_anti_affinity else "rec-embedding"),
                  tolerate_blocked=True)
        pin(node, pod)
        ground_truth[node.name] = {"no_place_to_move": [pod.name]}

    # ---- 7. 混合原因：孤儿容器 + 本机磁盘缓存 ----
    for i in range(3):
        node = blk(f"blk-mixed-{i}")
        orphan = Pod(name=f"adhoc-mixed-{i}", team="data", cpu=0.2, mem=0.4,
                     controller=("replicaset-adopted" if mods.adopt_orphans else None),
                     safe_to_evict=mods.adopt_orphans, tolerate_blocked=True)
        cache = Pod(name=f"cache-mixed-{i}", team="search", cpu=0.3, mem=0.5,
                    controller="statefulset", local_storage=True,
                    safe_to_evict=mods.annotate_cache,
                    evictable_cache=True, tolerate_blocked=True)
        pin(node, orphan)
        pin(node, cache)
        ground_truth[node.name] = {"no_controller": [orphan.name],
                                   "local_storage": [cache.name]}

    # ---- 8. 常规业务部署 ----
    deployments = []
    di = 0
    for prefix, count, night, day, cpu, mem in DEP_SPECS:
        for _ in range(count):
            team = TEAMS[di % len(TEAMS)]
            deployments.append(Deployment(
                name=f"{prefix}-{team}-{di}", team=team,
                night=night, day=day, cpu=cpu, mem=mem))
            di += 1

    # ---- 9. 初始集群：预建通用节点，把夜间副本调度上去 ----
    pre = math.ceil(NIGHT_CPU / 7.8 * 1.2)
    for _ in range(pre):
        cluster.new_node("m5.2xlarge", 0)
    for dep in deployments:
        for _ in range(dep.night):
            dep.seq += 1
            pod = Pod(name=f"{dep.name}-{dep.seq}", team=dep.team,
                      cpu=dep.cpu, mem=dep.mem,
                      controller="deployment", deployment=dep.name)
            schedule(cluster, pod, 0, "spread")
            cluster.dep_pods[dep.name].append(pod)

    return Built(cluster=cluster, deployments=deployments,
                 batch_nodes=batch_nodes, ground_truth=ground_truth)
