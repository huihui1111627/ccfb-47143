"""优化建议：每条对应一组改动，逐条重新推演，量化能多缩几台、省多少钱、有何风险。"""
from __future__ import annotations

from .models import Mods

RECOS = [
    {
        "id": "R1",
        "title": "给可丢弃的缓存容器加 safe-to-evict 标注",
        "desc": ("search 团队的 cache-store-0~3 和 cache-mixed-* 用的是可重建的本地缓存，"
                 "加 cluster-autoscaler.kubernetes.io/safe-to-evict: \"true\" 后缩容即可驱逐。"
                 "payments 团队的 ledger-store-* 是关键数据，保持不标。"),
        "risk": "中：缓存容器被驱逐后要冷启动重建缓存，短时回源压力上升，建议分批操作。",
        "mods": Mods(annotate_cache=True),
    },
    {
        "id": "R2",
        "title": "放宽 payments-api 的中断预算",
        "desc": ("payments-api 共 3 副本，PDB minAvailable=3 等于禁止一切主动驱逐。"
                 "改为 minAvailable=2（或 maxUnavailable=1），允许一次搬一个副本。"),
        "risk": "中：放宽后允许 1 个副本被驱逐，若同时再有 1 副本故障，服务只剩 1 副本，容量吃紧。",
        "mods": Mods(relax_pdb=True),
    },
    {
        "id": "R3",
        "title": "批处理小容器集中调度 + 装箱优先",
        "desc": ("夜间批处理小容器的落点从 5 台收敛到 2 台固定节点，调度器从均衡铺开改为装箱优先，"
                 "其余批处理节点的空闲计时不再被新容器打断。"),
        "risk": "中：批处理容量集中在 2 台，单台故障影响排队中的批任务；装箱优先降低副本分散度。",
        "mods": Mods(pack_and_concentrate=True),
    },
    {
        "id": "R4",
        "title": "把孤儿容器纳入控制器管理",
        "desc": ("adhoc-* 容器是手动创建、无控制器的 Pod，缩容无法驱逐。"
                 "用 ReplicaSet/Job 接管（或确认无状态后加可驱逐标注）。"),
        "risk": "低：接管后容器重建策略变化，需先确认这些容器没有依赖本机状态。",
        "mods": Mods(adopt_orphans=True),
    },
    {
        "id": "R5",
        "title": "独占亲和改为池化亲和",
        "desc": ("ads-exclusive-* 各自绑死一台节点（dedicated=blk-affinity-i）。"
                 "改成池化标签 affinity-pool=true，4 个容器可合并到 1 台。"),
        "risk": "中：失去节点级隔离，容器间可能相互干扰（噪声邻居），需配合资源限额。",
        "mods": Mods(pool_affinity=True),
    },
    {
        "id": "R6",
        "title": "（高风险）软化 rec-embedding 的反亲和",
        "desc": ("rec-embedding 6 副本两两互斥且只能落 nvme 大机型，永远占满 6 台 r5.4xlarge。"
                 "把强制反亲和改为 preferred 可合并到 2 台。"),
        "risk": "高：反亲和是刻意的可用性设计，软化后单台大机型故障会同时影响多个副本。不纳入组合方案。",
        "mods": Mods(soften_anti_affinity=True),
    },
]

# 组合方案：R1-R5（R6 风险太高不纳入）
COMBINED = Mods(annotate_cache=True, relax_pdb=True, pack_and_concentrate=True,
                adopt_orphans=True, pool_affinity=True)
