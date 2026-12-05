"""证据补全 A/B/C 正式取证的 Trace 审计（只读，不重跑实验）。

输入：eval_evidence_completion_abc.py --model real --repeats 3 的产物。
审计口径全部来自《证据补全子Agent-设计与测试方案》第 3/4 节：
- 同请求绑定指纹/组别/路由，trace_id 唯一；
- 首读/补证/成文三阶段证据定位符可回查；
- 五层 span 链（主控/技能、工具/证据、补证、模型、副作用）齐全；
- 模型用量覆盖、无 error span；
- 三组首读内容相同，A/B/C 模式语义一致；
- 只记 ID 与枚举，不把问题正文/用户原话写进审计字段。

本脚本只出工程审计结论，不签放量许可。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BASE_SPANS = ("request", "control.select_skill", "control.execute",
              "tool.invoke", "control.verify", "control.answer", "llm")
SUPPLEMENT_SPANS = ("supplement.delegate", "supplement.decide",
                    "supplement.read_next")
ALLOWED_MODES = {"A": "baseline", "B": "coverage_only", "C": "coverage_plus"}
ALLOWED_TRIGGERS = {"no_gap", "real_gap_with_cursor"}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="runs/evidence-completion-abc-REAL.json")
    ap.add_argument("--out", default="runs/trace-audit-evidence-completion.json")
    args = ap.parse_args()

    data = _load(ROOT / args.inp)
    runs = data["runs"]
    runtime_fp = data.get("runtime_fingerprint", "")

    # 1) 身份与链路
    trace_ids = [r.get("trace_id", "") for r in runs]
    id_unique = bool(runs) and all(trace_ids) and len(set(trace_ids)) == len(runs)
    version_ok = all(r.get("trace_version") == runtime_fp for r in runs)
    spans_ok = all(all(s in r.get("trace_spans", []) for s in BASE_SPANS) for r in runs)
    error_free = all(r["trace_summary"].get("status") == "ok"
                     and not r["trace_summary"].get("errors")
                     and not r["trace_summary"].get("missing_usage_spans") for r in runs)
    usage_ok = data.get("model") == "rule" or all(
        r["trace_summary"].get("usage_covered") == 1.0 for r in runs)

    # 2) 三阶段定位符与模式语义
    locators = []
    for r in runs:
        ct = r.get("completion_trace") or {}
        locators.append(bool(ct.get("first_read_locators"))
                        and (r["group"] == "A" or bool(ct.get("answer_item_statuses")))
                        and (r["completion_mode"] != "coverage_plus"
                             or bool(ct.get("supplement_trigger"))))
    locator_ok = all(locators)
    mode_ok = all(r.get("completion_mode") == ALLOWED_MODES[r["group"]] for r in runs)
    trigger_ok = all((r["completion_trace"] or {}).get("supplement_trigger", "") in ALLOWED_TRIGGERS
                     for r in runs if r["group"] != "A")

    # 3) 补证语义：C 组委派轮必须留下 decide/read_next 与新增定位符
    delegated = [r for r in runs if r["group"] == "C" and r.get("delegated")]
    sup_ok = bool(delegated) and all(
        all(s in r["trace_spans"] for s in SUPPLEMENT_SPANS[:3])
        and bool((r["completion_trace"] or {}).get("supplement_locators"))
        and r["steps"] > 0
        for r in delegated)
    # 未委派的 C 轮不得凭空出现补证新增定位符
    no_fake_sup = all(not (r["completion_trace"] or {}).get("supplement_locators")
                      for r in runs if r["group"] == "C" and not r.get("delegated"))

    # 4) 三组同首读（按题目 × 重复对齐）
    first_read_ok = True
    first_read_mismatch = []
    for task_id in sorted({r["task_id"] for r in runs}):
        for rep in range(data.get("repeats", 1)):
            locs = {}
            for group in "ABC":
                hit = next((r for r in runs if r["task_id"] == task_id
                            and r["group"] == group and r["repeat"] == rep), None)
                if hit is None:
                    first_read_ok = False
                    continue
                locs[group] = tuple((hit["completion_trace"] or {}).get("first_read_locators") or [])
            if len({tuple(v) for v in locs.values()}) != 1:
                first_read_ok = False
                first_read_mismatch.append(dict(task_id=task_id, repeat=rep, locators=locs))

    # 5) 审计字段不落正文：问题原文不得出现在结构化审计字段里
    questions = {r.get("question", "") for r in runs if r.get("question")}
    audit_blob = json.dumps([r.get("completion_trace") for r in runs], ensure_ascii=False)
    no_body_in_audit = not any(q and q in audit_blob for q in questions)

    checks = {
        "trace_id_unique": id_unique,
        "fingerprint_bound_to_all_runs": version_ok,
        "five_layer_spans_present": spans_ok,
        "no_error_or_missing_usage": error_free,
        "provider_usage_covered": usage_ok,
        "three_stage_locators_present": locator_ok,
        "mode_semantics_match": mode_ok,
        "trigger_enum_valid": trigger_ok,
        "delegation_spans_and_refs": sup_ok,
        "no_fake_supplement_refs": no_fake_sup,
        "same_first_read_across_abc": first_read_ok,
        "no_question_body_in_audit": no_body_in_audit,
    }
    report = dict(
        note="工程审计口径；不签放量许可。24h×2 窗口、双人核准、负责人冻结门槛另行完成。",
        source=args.inp, runs=len(runs),
        runtime_fingerprint=runtime_fp,
        model=data.get("model_id", ""), repeats=data.get("repeats"),
        first_read_pages=data.get("first_read_pages"),
        delegated_runs=len(delegated),
        first_read_mismatch=first_read_mismatch,
        checks=checks,
        passed=sum(checks.values()), total=len(checks),
    )
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"trace-audit-evidence-completion {report['passed']}/{report['total']} -> {out}")
    for k, ok in checks.items():
        if not ok:
            print("FAIL", k)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
