"""调度器 + 缩容判断引擎。

调度器模拟常见行为：污点/容忍、nodeSelector、容器间反亲和、资源请求检查，
打分支持"均衡铺开"(spread，类似 K8s 默认) 和"装箱优先"(pack)。
缩容判断对照 cluster-autoscaler：利用率阈值、连续空闲时长、扩容冷却、
本机磁盘/无控制器/PDB 检查，以及"把容器搬到别的节点"的模拟放置。
"""
from __future__ import annotations

from collections import defaultdict

from .models import (
    COOLDOWN_MIN, MAX_DELETE_PER_PASS, NODE_TYPES, UNEEDED_MIN, UTIL_THRESHOLD,
    Pod, Node, in_night,
)


class Cluster:
    def __init__(self):
        self.nodes: list[Node] = []
        self.pdbs: dict[str, dict] = {}
        self.dep_pods: dict[str, list[Pod]] = defaultdict(list)
        self.node_seq = 0

    def new_node(self, type_name: str, now: int, labels=None,
                 tainted_blocked: bool = False, name: str | None = None) -> Node:
        spec = NODE_TYPES[type_name]
        self.node_seq += 1
        node = Node(
            name=name or f"ip-10-0-{self.node_seq:03d}",
            type_name=type_name, cpu=spec["cpu"], mem=spec["mem"], price=spec["price"],
            labels=dict(labels or {}), tainted_blocked=tainted_blocked, created_min=now)
        # 每台节点都有 DaemonSet 守护容器，缩容判断时忽略
        for dn, c, m in (("node-agent", 0.1, 0.2), ("log-agent", 0.1, 0.3)):
            node.add(Pod(name=f"{dn}@{node.name}", team="infra", cpu=c, mem=m,
                         controller="daemonset", daemon=True, tolerate_blocked=True))
        self.nodes.append(node)
        return node


# ---------------- 调度器 ----------------

def selector_ok(node: Node, pod: Pod) -> bool:
    return all(node.labels.get(k) == v for k, v in pod.node_selector.items())


def taint_ok(node: Node, pod: Pod) -> bool:
    return not node.tainted_blocked or pod.tolerate_blocked


def fits(node: Node, pod: Pod) -> bool:
    return (node.used_cpu + pod.cpu <= node.cpu + 1e-9
            and node.used_mem + pod.mem <= node.mem + 1e-9)


def feasible_nodes(cluster: Cluster, pod: Pod) -> list[Node]:
    out = []
    for n in cluster.nodes:
        if not (selector_ok(n, pod) and taint_ok(n, pod) and fits(n, pod)):
            continue
        if pod.anti_affinity_group and any(
                p.anti_affinity_group == pod.anti_affinity_group for p in n.pods):
            continue
        out.append(n)
    return out


def pick_type(pod: Pod) -> str:
    return "m5.2xlarge" if (pod.cpu <= 7.5 and pod.mem <= 30.0) else "r5.4xlarge"


def schedule(cluster: Cluster, pod: Pod, now: int, mode: str = "spread") -> Node:
    """放不下就扩容一台新节点（模拟 CA 的扩容）。"""
    cands = feasible_nodes(cluster, pod)
    if not cands:
        node = cluster.new_node(pick_type(pod), now)
    elif mode == "pack":
        node = max(cands, key=lambda n: n.used_cpu / n.cpu)
    else:  # spread：均衡铺开，类似 K8s 默认调度倾向
        node = min(cands, key=lambda n: n.used_cpu / n.cpu + n.used_mem / n.mem)
    node.add(pod)
    pod.node = node
    return node


def note_pod_added(node: Node, now: int):
    """新容器调度到节点上：打断该节点的空闲计时（夜间累计打断次数）。"""
    if node.unneeded_since is not None and in_night(now):
        node.resets_night += 1
    node.unneeded_since = None


# ---------------- 缩容判断 ----------------

def pod_block_reasons(cluster: Cluster, pod: Pod) -> list[tuple[str, str]]:
    """单个容器挡住缩容的原因（可同时多条）。"""
    if pod.daemon:
        return []
    out = []
    if pod.controller is None and not pod.safe_to_evict:
        out.append(("no_controller", "容器不属于任何控制器，驱逐后没有控制器负责重建"))
    if pod.local_storage and not pod.safe_to_evict:
        out.append(("local_storage", "容器使用本机磁盘且未加 safe-to-evict 标注，驱逐会丢本地数据"))
    if pod.pdb and pod.pdb in cluster.pdbs:
        pdb = cluster.pdbs[pod.pdb]
        healthy = len(cluster.dep_pods[pdb["deployment"]])
        if healthy - 1 < pdb["min_available"]:
            out.append(("pdb", f"中断预算 {pod.pdb}：minAvailable={pdb['min_available']}，"
                               f"当前健康副本={healthy}，一个都不能动"))
    return out


def node_pod_reasons(cluster: Cluster, node: Node) -> list[tuple[str, Pod, str]]:
    return [(r, p, d) for p in node.pods for r, d in pod_block_reasons(cluster, p)]


def relocation_check(cluster: Cluster, node: Node):
    """模拟把节点上的容器全部搬到别的节点（CA 的模拟放置）。

    返回 (能否搬走, 失败原因列表)。失败区分两种：
    - affinity_pinned：选择条件只匹配本机，根本没有候选节点
    - no_place_to_move：有候选节点，但资源不够或受反亲和限制放不下
    """
    others = [n for n in cluster.nodes if n is not node]
    free = {id(n): [n.cpu - n.used_cpu, n.mem - n.used_mem] for n in others}
    groups = {id(n): {p.anti_affinity_group for p in n.pods if p.anti_affinity_group}
              for n in others}
    fails = []
    movable = sorted((p for p in node.pods if not p.daemon), key=lambda p: -p.cpu)
    for p in movable:
        cands = [n for n in others if selector_ok(n, p) and taint_ok(n, p)]
        if not cands:
            fails.append(("affinity_pinned", p, "节点选择/亲和条件只匹配本节点，没有别的节点可去"))
            continue
        placed = False
        for n in cands:
            f = free[id(n)]
            if (f[0] >= p.cpu - 1e-9 and f[1] >= p.mem - 1e-9
                    and not (p.anti_affinity_group and p.anti_affinity_group in groups[id(n)])):
                f[0] -= p.cpu
                f[1] -= p.mem
                if p.anti_affinity_group:
                    groups[id(n)].add(p.anti_affinity_group)
                placed = True
                break
        if not placed:
            fails.append(("no_place_to_move", p, "其他节点资源不足或受反亲和限制，放不下该容器"))
    return (not fails, fails)


def diagnose_node(cluster: Cluster, node: Node, now: int):
    """诊断一台节点：(状态, 原因条目)。条目为 (原因, 容器名, 团队, 说明)。"""
    if node.util() >= UTIL_THRESHOLD:
        return "needed", []
    entries = [(r, p.name, p.team, d) for p in node.pods
               for r, d in pod_block_reasons(cluster, p)]
    if entries:
        return "blocked", entries
    streak = now - node.unneeded_since if node.unneeded_since is not None else 0
    if streak < UNEEDED_MIN:
        if node.resets_night >= 2:
            return "blocked", [("churn", "-", "data",
                                f"夜间空闲计时已被新调度的小容器打断 {node.resets_night} 次，"
                                f"连续空闲始终凑不够 {UNEEDED_MIN} 分钟")]
        return "pending", []
    ok, fails = relocation_check(cluster, node)
    if not ok:
        return "blocked", [(r, p.name, p.team, d) for r, p, d in fails]
    return "removable", []


def drain(cluster: Cluster, node: Node, now: int, mode: str, place_churn):
    """驱逐节点上全部非 daemon 容器并移除节点。"""
    pods = [p for p in node.pods if not p.daemon]
    for p in pods:
        node.remove(p)
    for p in pods:
        if p.churn:
            place_churn(p)          # 批处理容器重新绑到批处理节点池
        else:
            schedule(cluster, p, now, mode)
    cluster.nodes.remove(node)


def autoscaler_pass(cluster: Cluster, now: int, mode: str, place_churn) -> int:
    """一轮缩容判断，返回本轮缩掉的节点数。"""
    for n in cluster.nodes:
        if n.util() < UTIL_THRESHOLD and now - n.created_min >= COOLDOWN_MIN:
            if n.unneeded_since is None:
                n.unneeded_since = now
        else:
            n.unneeded_since = None
    removed = 0
    for n in sorted(list(cluster.nodes), key=lambda x: x.util()):
        if removed >= MAX_DELETE_PER_PASS:
            break
        if n.unneeded_since is None or now - n.unneeded_since < UNEEDED_MIN:
            continue
        if node_pod_reasons(cluster, n):
            continue
        ok, _ = relocation_check(cluster, n)
        if ok:
            drain(cluster, n, now, mode, place_churn)
            removed += 1
    return removed


# ---------------- 负载 ----------------

def target_replicas(dep, minute: int) -> int:
    """一天的副本曲线：07-09 点扩容，19-21 点缩容，其余夜间水平。"""
    h = minute / 60
    if 7 <= h < 9:
        f = (h - 7) / 2
    elif 9 <= h < 19:
        f = 1.0
    elif 19 <= h < 21:
        f = 1 - (h - 19) / 2
    else:
        f = 0.0
    return round(dep.night + (dep.day - dep.night) * f)


def adjust_deployment(cluster: Cluster, dep, now: int, mode: str):
    pods = cluster.dep_pods[dep.name]
    target = target_replicas(dep, now)
    while len(pods) > target:           # 缩副本：先删最新的
        victim = pods.pop()
        victim.node.remove(victim)
    while len(pods) < target:           # 扩副本：调度（可能触发扩容）
        dep.seq += 1
        p = Pod(name=f"{dep.name}-{dep.seq}", team=dep.team, cpu=dep.cpu, mem=dep.mem,
                controller="deployment", deployment=dep.name)
        node = schedule(cluster, p, now, mode)
        note_pod_added(node, now)
        pods.append(p)


# ---------------- 快照 ----------------

def take_snapshot(cluster: Cluster, now: int) -> dict:
    blocked, needed, pending = [], 0, 0
    for n in cluster.nodes:
        status, entries = diagnose_node(cluster, n, now)
        if status == "blocked":
            blocked.append({
                "name": n.name, "type": n.type_name, "util": round(n.util(), 3),
                "price": n.price, "night_cost": round(n.price * 8, 2),
                "entries": [{"reason": r, "pod": p, "team": t, "detail": d}
                            for r, p, t, d in entries],
                "pods": [{"name": p.name, "team": p.team, "cpu": p.cpu, "mem": p.mem,
                          "controller": p.controller or "无", "daemon": p.daemon,
                          "local_storage": p.local_storage,
                          "safe_to_evict": p.safe_to_evict} for p in n.pods],
            })
        elif status == "needed":
            needed += 1
        else:
            pending += 1
    blocked.sort(key=lambda b: b["name"])
    return {
        "minute": now, "total": len(cluster.nodes), "blocked": blocked,
        "needed": needed, "pending": pending,
        "naive_remaining": sum(1 for n in cluster.nodes if n.util() >= UTIL_THRESHOLD),
    }
