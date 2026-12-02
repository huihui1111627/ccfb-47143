"""按分钟推进的一天仿真：负载变化 -> 调度/扩缩 -> 缩容判断 -> 采样与成本核算。"""
from __future__ import annotations

import random
from collections import defaultdict

from .engine import (adjust_deployment, autoscaler_pass, diagnose_node,
                     note_pod_added, take_snapshot)
from .models import (DAY_MINUTES, PASS_INTERVAL, RECORD_INTERVAL, SNAPSHOT_MIN,
                     Mods, Pod, in_night)


def simulate(built, mods: Mods, seed: int = 7) -> dict:
    cluster = built.cluster
    rng = random.Random(seed)
    mode = "pack" if mods.pack_and_concentrate else "spread"
    # R3：批处理小容器从 5 台收敛到 2 台固定节点
    batch_allowed = list(built.batch_nodes[:2] if mods.pack_and_concentrate
                         else built.batch_nodes)
    state = {"now": 0, "rr": 0}
    churn_live: list[Pod] = []
    churn_seq = 0

    def place_churn(pod: Pod):
        alive = [n for n in batch_allowed if n in cluster.nodes]
        node = alive[state["rr"] % len(alive)]
        state["rr"] += 1
        node.add(pod)
        pod.node = node
        note_pod_added(node, state["now"])
        if pod not in churn_live:
            churn_live.append(pod)

    records = []                      # (分钟, 总节点数, 朴素判据剩余节点数)
    cost_by_reason = defaultdict(float)
    cost_by_team = defaultdict(float)
    snapshot = None

    for now in range(DAY_MINUTES):
        state["now"] = now

        # 1. 业务副本随负载曲线伸缩
        for dep in built.deployments:
            adjust_deployment(cluster, dep, now, mode)

        # 2. 批处理临时小容器：每分钟来一个，活 6-10 分钟
        churn_seq += 1
        place_churn(Pod(name=f"batch-job-{churn_seq}", team="data", cpu=0.1, mem=0.2,
                        controller="cronjob", tolerate_blocked=True,
                        ttl=rng.randint(6, 10), churn=True,
                        node_selector={"pool": "batch"}))
        for p in list(churn_live):
            p.ttl -= 1
            if p.ttl <= 0:
                if p.node is not None:
                    p.node.remove(p)
                churn_live.remove(p)

        # 3. 缩容判断
        if now % PASS_INTERVAL == 0:
            autoscaler_pass(cluster, now, mode, place_churn)

        # 4. 采样 + 夜间成本核算
        if now % RECORD_INTERVAL == 0:
            records.append((now, len(cluster.nodes),
                            sum(1 for n in cluster.nodes if n.util() >= 0.5)))
            if in_night(now):
                for n in cluster.nodes:
                    status, entries = diagnose_node(cluster, n, now)
                    if status == "blocked":
                        c = n.price * RECORD_INTERVAL / 60
                        reasons = sorted({e[0] for e in entries})
                        teams = sorted({e[2] for e in entries})
                        for r in reasons:
                            cost_by_reason[r] += c / len(reasons)
                        for t in teams:
                            cost_by_team[t] += c / len(teams)

        # 5. 02:00 夜间快照
        if now == SNAPSHOT_MIN:
            snapshot = take_snapshot(cluster, now)

    return {
        "records": records,
        "snapshot": snapshot,
        "cost_by_reason": dict(cost_by_reason),
        "cost_by_team": dict(cost_by_team),
        "cost_total": sum(cost_by_reason.values()),
        "ground_truth": built.ground_truth,
    }
