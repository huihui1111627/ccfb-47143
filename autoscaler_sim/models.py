"""基础数据模型与缩容参数。

缩容判断参数对照 cluster-autoscaler 的常见默认值。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# ---- 缩容判断参数（对照 cluster-autoscaler）----
UTIL_THRESHOLD = 0.5      # --scale-down-utilization-threshold：利用率低于该值才算"不需要"
UNEEDED_MIN = 10          # --scale-down-unneeded-time：连续不需要多少分钟才缩
COOLDOWN_MIN = 10         # --scale-down-delay-after-add：新节点扩容后冷却期
MAX_DELETE_PER_PASS = 10  # 每轮最多缩掉的节点数
PASS_INTERVAL = 2         # 每隔多少分钟做一轮缩容判断
RECORD_INTERVAL = 10      # 曲线采样间隔（分钟）

DAY_MINUTES = 1440
SNAPSHOT_MIN = 120                         # 夜间快照时刻：02:00
NIGHT_WINDOWS = ((0, 360), (1320, 1440))   # 夜间窗口 00:00-06:00 / 22:00-24:00（共 8 小时）

NODE_TYPES = {
    # 机型: cpu(核) / mem(GiB) / 单价(美元/小时)
    "m5.2xlarge": {"cpu": 8.0, "mem": 32.0, "price": 0.384},
    "r5.4xlarge": {"cpu": 16.0, "mem": 128.0, "price": 1.008},
}

# 挡住缩容的原因（生成数据时的真值与仿真检测共用同一套词表）
REASON_LOCAL_STORAGE = "local_storage"
REASON_NO_CONTROLLER = "no_controller"
REASON_PDB = "pdb"
REASON_AFFINITY = "affinity_pinned"
REASON_CHURN = "churn"
REASON_NO_FIT = "no_place_to_move"

REASON_LABELS = {
    REASON_LOCAL_STORAGE: "本机磁盘未标可驱逐",
    REASON_NO_CONTROLLER: "容器无控制器",
    REASON_PDB: "中断预算(PDB)限制",
    REASON_AFFINITY: "亲和条件只匹配本机",
    REASON_CHURN: "空闲计时被新容器打断",
    REASON_NO_FIT: "搬走后无处可放",
}


def in_night(minute: int) -> bool:
    return any(a <= minute < b for a, b in NIGHT_WINDOWS)


@dataclass
class Mods:
    """优化建议对应的改动开关，仿真时套用。"""
    annotate_cache: bool = False        # R1 给可丢弃缓存容器加 safe-to-evict
    relax_pdb: bool = False             # R2 放宽 payments-api 的 PDB
    pack_and_concentrate: bool = False  # R3 装箱优先 + 批处理小容器集中
    adopt_orphans: bool = False         # R4 孤儿容器纳入控制器
    pool_affinity: bool = False         # R5 独占亲和改池化亲和
    soften_anti_affinity: bool = False  # R6 软化反亲和（高风险）


@dataclass
class Pod:
    name: str
    team: str
    cpu: float                       # 核
    mem: float                       # GiB
    controller: str | None = "deployment"   # None 表示孤儿容器
    deployment: str | None = None
    daemon: bool = False             # DaemonSet 容器，缩容判断时忽略
    local_storage: bool = False      # 使用本机磁盘(emptyDir/hostPath)
    safe_to_evict: bool = False      # cluster-autoscaler.kubernetes.io/safe-to-evict
    pdb: str | None = None
    node_selector: dict = field(default_factory=dict)
    tolerate_blocked: bool = False   # 是否容忍专用节点的污点
    anti_affinity_group: str | None = None  # 同组容器两两不能同机
    evictable_cache: bool = False    # 真值：本地缓存其实可丢弃（R1 的依据）
    ttl: int | None = None           # 剩余存活分钟（批处理临时容器）
    churn: bool = False              # 是否批处理临时小容器
    node: "Node | None" = None


@dataclass
class Node:
    name: str
    type_name: str
    cpu: float
    mem: float
    price: float                     # 美元/小时
    labels: dict = field(default_factory=dict)
    tainted_blocked: bool = False    # 专用节点污点（普通容器不可调度上来）
    pods: list = field(default_factory=list)
    used_cpu: float = 0.0
    used_mem: float = 0.0
    util_cpu: float = 0.0            # 不计 daemon 容器
    util_mem: float = 0.0
    created_min: int = 0
    unneeded_since: int | None = None
    resets_night: int = 0            # 夜间空闲计时被打断的次数

    def add(self, pod: Pod):
        self.pods.append(pod)
        self.used_cpu += pod.cpu
        self.used_mem += pod.mem
        if not pod.daemon:
            self.util_cpu += pod.cpu
            self.util_mem += pod.mem

    def remove(self, pod: Pod):
        self.pods.remove(pod)
        self.used_cpu -= pod.cpu
        self.used_mem -= pod.mem
        if not pod.daemon:
            self.util_cpu -= pod.cpu
            self.util_mem -= pod.mem

    def util(self) -> float:
        """节点利用率：cpu/mem 取大者（与 CA 一致，不计 DaemonSet 容器）。"""
        return max(self.util_cpu / self.cpu, self.util_mem / self.mem)


@dataclass
class Deployment:
    name: str
    team: str
    night: int      # 夜间副本数
    day: int        # 白天副本数
    cpu: float
    mem: float
    seq: int = 0
