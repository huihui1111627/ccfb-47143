"""入口：造数据 -> 基线仿真 -> 验收对照 -> 逐条建议推演 -> 组合推演 -> 生成报告。

用法：python3 main.py [--seed 7] [--out out]
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from autoscaler_sim import generator, recommendations, report, simulation
from autoscaler_sim.models import REASON_LABELS, Mods


def verify(result: dict) -> dict:
    """验收：02:00 快照里每台缩不掉的节点，检测原因要和造数据设定逐台对上。"""
    gt = result["ground_truth"]
    detected = {b["name"]: {e["reason"] for e in b["entries"]}
                for b in result["snapshot"]["blocked"]}
    rows, ok = [], True
    for node in sorted(gt):
        exp = set(gt[node])
        det = detected.get(node)
        match = det == exp
        ok &= match
        rows.append({"node": node, "expected": sorted(exp),
                     "detected": sorted(det) if det else [], "match": match})
    unexpected = sorted(set(detected) - set(gt))
    ok &= not unexpected
    return {"rows": rows, "unexpected": unexpected, "ok": ok}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="out")
    args = ap.parse_args()

    print("== 基线仿真（造数据 + 一天负载推演）==")
    base = simulation.simulate(generator.build(Mods()), Mods(), args.seed)
    snap = base["snapshot"]
    ver = verify(base)

    print(f"白天峰值节点数: {max(r[1] for r in base['records'])}")
    print(f"夜间 02:00 实际节点数: {snap['total']} "
          f"（正常需要 {snap['needed']}，缩不掉 {len(snap['blocked'])}）")
    print(f"朴素判据（利用率<50% 即缩）认为应剩: {snap['naive_remaining']} 台，"
          f"差 {snap['total'] - snap['naive_remaining']} 台")
    print(f"每晚因缩不掉多花: ${base['cost_total']:.2f}")

    print("\n== 验收：逐台对照 ==")
    for r in ver["rows"]:
        mark = "✓" if r["match"] else "✗"
        exp = ",".join(r["expected"])
        det = ",".join(r["detected"]) or "（未检测到）"
        print(f"  [{mark}] {r['node']:<16} 设定: {exp:<28} 检测: {det}")
    if ver["unexpected"]:
        print(f"  ✗ 意外出现的缩不掉节点: {ver['unexpected']}")
    matched = sum(1 for r in ver["rows"] if r["match"])
    print(f"结果: {matched}/{len(ver['rows'])} 台对上，"
          f"意外节点 {len(ver['unexpected'])} 台 -> {'验收通过' if ver['ok'] else '验收未通过'}")

    print("\n== 逐条建议推演 ==")
    reco_rows = []
    for reco in recommendations.RECOS:
        res = simulation.simulate(generator.build(reco["mods"]), reco["mods"], args.seed)
        saved = snap["total"] - res["snapshot"]["total"]
        cost_saved = base["cost_total"] - res["cost_total"]
        reco_rows.append({**{k: reco[k] for k in ("id", "title", "desc", "risk")},
                          "nodes_saved": saved, "cost_saved": round(cost_saved, 2)})
        print(f"  {reco['id']} {reco['title']}: 多缩 {saved} 台，每晚省 ${cost_saved:.2f}")

    print("\n== 组合方案（R1-R5）==")
    comb_mods = recommendations.COMBINED
    comb = simulation.simulate(generator.build(comb_mods), comb_mods, args.seed)
    comb_saved = snap["total"] - comb["snapshot"]["total"]
    comb_cost_saved = base["cost_total"] - comb["cost_total"]
    print(f"夜间节点 {snap['total']} -> {comb['snapshot']['total']} 台，"
          f"每晚省 ${comb_cost_saved:.2f}")

    data = {
        "seed": args.seed,
        "reason_labels": REASON_LABELS,
        "times": [r[0] for r in base["records"]],
        "baseline_nodes": [r[1] for r in base["records"]],
        "naive_nodes": [r[2] for r in base["records"]],
        "combined_nodes": [r[1] for r in comb["records"]],
        "snapshot": snap,
        "verification": ver,
        "baseline_summary": {
            "night_total": snap["total"],
            "naive_night": snap["naive_remaining"],
            "cost_total": round(base["cost_total"], 2),
        },
        "combined_summary": {
            "night_total": comb["snapshot"]["total"],
            "cost_total": round(comb["cost_total"], 2),
            "nodes_saved": comb_saved,
            "cost_saved": round(comb_cost_saved, 2),
        },
        "recos": reco_rows,
        "cost": {
            "total": round(base["cost_total"], 2),
            "by_reason": sorted(((k, round(v, 2)) for k, v in base["cost_by_reason"].items()),
                                key=lambda x: -x[1]),
            "by_team": sorted(((k, round(v, 2)) for k, v in base["cost_by_team"].items()),
                              key=lambda x: -x[1]),
        },
    }
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "report.html")
    report.render(data, path)
    print(f"\n报告已生成: {path}")


if __name__ == "__main__":
    main()
