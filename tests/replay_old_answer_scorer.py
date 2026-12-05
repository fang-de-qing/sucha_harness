"""用旧答卷离线回放新评分器：证明 S-03 从绿变红。

诚实边界：冻结答卷只存了 reply / route / tool_path，没有工具结构化 data，
也没有 evidence 明细。因此只回放用户可见文本维度（必需事实/禁止事实），
工具结果维度记为"旧答卷未存，不可回放"，不伪造通过或失败。

用法：.venv/Scripts/python.exe -B tests/replay_old_answer_scorer.py [--old PATH] [--out PATH]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OLD = ROOT / "runs" / "harness-v2-acceptance-final.json"
CASES = ROOT / "tests" / "fixtures" / "harness_v2" / "cases.json"
OUT = ROOT / "runs" / "handoff-20261204-2154" / "old-answer-scorer-replay.json"


def replay(old_path: Path, out_path: Path) -> dict:
    old = json.loads(old_path.read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in json.loads(CASES.read_text(encoding="utf-8"))["cases"]}
    rows = []
    for rec in old["cases"]:
        case = cases.get(rec["id"])
        if not case or not (case.get("required_facts") or case.get("forbidden_facts")):
            continue  # 只对新增命名断言的题回放；其余题新旧口径同义，无回放价值
        reply = rec.get("reply", "") or ""
        missing = [f for f in case.get("required_facts", []) if f not in reply]
        banned = [f for f in case.get("forbidden_facts", []) if f in reply]
        new_ok = not missing and not banned
        rows.append(dict(
            id=rec["id"], question=rec.get("question", ""), old_passed=rec.get("passed"),
            new_text_passed=new_ok,
            required_missing=missing, forbidden_hit=banned,
            tool_result_dimension="旧答卷未存工具结构化 data，不可回放",
            flipped=bool(rec.get("passed")) != new_ok,
        ))
    report = dict(
        note="旧答卷用新评分器的文本维度离线回放；S-03 必须从绿变红。",
        old_file=str(old_path), source_of_reply="冻结答卷原样 reply，未修改、未重跑",
        cases=rows,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", default=str(OLD))
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    r = replay(Path(args.old), Path(args.out))
    for row in r["cases"]:
        print(f"{row['id']}: 旧={row['old_passed']} 新(文本)={row['new_text_passed']} "
              f"翻转={row['flipped']} 缺={row['required_missing']} 禁={row['forbidden_hit']}")
    print("报告:", args.out)
