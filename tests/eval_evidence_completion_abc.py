"""证据补全 A/B/C 同题配对驱动（方案第 4 节）。

A baseline        = 当前主控直答，无待答项/成文覆盖/补证；
B coverage_only   = A + 待答项 + 证据合并 + 成文覆盖，禁止补证 Worker；
C coverage_plus   = 与 B 相同，但真实缺口可触发补证 Worker。

纪律：
- 三组同模型、同参数、同材料、同身份、同初始页、同版本、同总预算；
  首读页数由 HARNESS_FIRST_READ_PAGES 统一给定，不随组别变化。
- 这里只产逐题轨迹与观察值；门槛须由负责人看答卷前冻结，本脚本不判定上线。
- 默认不调用真实模型（--model rule），避免把观察值误当签名证据。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GROUPS = {
    "A": "baseline",
    "B": "coverage_only",
    "C": "coverage_plus",
}


def _load_tasks():
    data = json.loads((ROOT / "tests/fixtures/harness_longform/tasks.json").read_text(encoding="utf-8"))
    return list(data["tasks"]) + [data["short_control"]]


def _flat_spans(node, out=None):
    out = [] if out is None else out
    if not node:
        return out
    out.append(node)
    for child in node.get("children") or []:
        _flat_spans(child, out)
    return out


def _run_one(task, group, repeat, *, model, first_pages, version):
    from app.agent.harness.control import ask
    from app.service.telemetry import measure, summary, trace_tree
    from tests.support.longform_env import longform_env, build_rows

    task["_slice_rows"] = build_rows(task)
    env = {
        "HARNESS_EVIDENCE_COMPLETION_MODE": GROUPS[group],
        "HARNESS_FIRST_READ_PAGES": str(first_pages),
        # A 组也用统一首读页数，并关掉旧 Reader：三组同材料、同预算。
        "HARNESS_ABC_FIXED_FIRST_READ": "true",
    }
    run_id = f"abc-{task['id']}-{group}-{repeat}"
    with longform_env(task), patch.dict("os.environ", env):
        overrides = []
        if model == "rule":
            async def _no_model(*a, **k):
                raise RuntimeError("abc rule mode")
            overrides.append(patch("app.agent.workflow.answer.complete", side_effect=_no_model))
        for p in overrides:
            p.start()
        try:
            # 正式取证：每次请求一个根，绑定指纹/组别/路由；trace_tree 与 summary 都归本条。
            with measure(mode=group, route="harness/evidence-completion",
                         version=version, session_id=run_id) as meter:
                answer = asyncio.run(ask(task["question"], user_id="u_jia",
                                         space_id="space_jia", run_id=run_id))
            trace_sum = summary(meter)
            spans = _flat_spans(trace_tree(meter))
        finally:
            for p in overrides:
                p.stop()
    points = task.get("required_points") or []
    reply = answer.get("reply", "")
    hits = [p for p in points if p in reply]
    ids = set(answer.get("evidence_ids") or [])
    support = {p: bool(ids & {r["id"] for r in task["_slice_rows"] if p in r.get("content", "")})
               for p in points}
    cov = answer.get("draft_coverage") or {}
    sup = answer.get("supplement") or {}
    ct = next((s for s in spans if s.get("name") == "control.completion_trace"), {})
    llm_spans = [s for s in spans if s.get("name") == "llm"]
    return dict(
        task_id=task["id"], kind=task.get("kind", ""), group=group, repeat=repeat,
        coverage=round(len(hits) / len(points), 4) if points else None,
        citation_support=round(sum(support.values()) / len(support), 4) if support else None,
        delegated=bool(sup.get("delegated")),
        steps=sup.get("steps", 0),
        stop_reason=sup.get("stop_reason", ""),
        miss_stage=cov.get("miss_stage", ""),
        patched=cov.get("patched", False),
        answer_items=len(answer.get("answer_items") or []),
        evidence_ids=sorted(ids),
        reply=reply,
        completion_mode=answer.get("completion_mode", ""),
        # 正式 Trace 取证字段
        trace_id=trace_sum.get("trace_id", ""),
        trace_version=version,
        trace_spans=[s.get("name", "") for s in spans],
        trace_summary={k: trace_sum.get(k) for k in (
            "status", "started_at", "finished_at", "duration_ms", "llm_calls",
            "tool_calls", "errors", "usage_missing", "usage_covered",
            "missing_usage_spans")},
        provider_usage=[s.get("provider_usage") for s in llm_spans],
        completion_trace={k: ct.get(k) for k in (
            "completion_mode", "answer_item_count", "answer_item_statuses",
            "supplement_trigger", "supplement_delegated", "supplement_steps",
            "supplement_stop_reason", "miss_stage", "draft_patched",
            "first_read_locators", "supplement_locators", "draft_locators",
            "completion_locator_count")},
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/evidence-completion-abc.json")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--first-read-pages", type=int, default=1)
    ap.add_argument("--model", choices=["rule", "real"], default="rule")
    args = ap.parse_args()

    from app.config.provenance import fingerprint, release_fingerprint
    from app.config.settings import settings
    runtime_fp = fingerprint()
    release_fp = release_fingerprint()
    report = dict(
        rubric_version="meeting-scope-v2",
        note="正式取证包：含五层 Trace 与指纹，但不等于放量许可。"
             "24h×2 窗口、双人核准、负责人冻结门槛须另行完成。",
        trace_policy="按请求绑定指纹/组别/路由；只记 ID 与枚举，不记正文或用户原话。",
        model=args.model,
        model_id=settings.llm.model if args.model == "real" else "rule-fallback",
        provider="dashscope-compatible" if args.model == "real" else "none",
        runtime_fingerprint=runtime_fp, release_fingerprint=release_fp,
        first_read_pages=args.first_read_pages,
        repeats=args.repeats, groups=GROUPS, runs=[],
    )
    for task in _load_tasks():
        for group in GROUPS:
            for rep in range(args.repeats):
                report["runs"].append(_run_one(
                    task, group, rep, model=args.model,
                    first_pages=args.first_read_pages, version=runtime_fp))

    by = {}
    for r in report["runs"]:
        by.setdefault(r["task_id"], {}).setdefault(r["group"], []).append(r)

    def avg(rows, key):
        vals = [r[key] for r in rows if r.get(key) is not None]
        return round(statistics.mean(vals), 4) if vals else None

    report["summary"] = {}
    for group in GROUPS:
        rows = [r for r in report["runs"] if r["group"] == group
                and r["task_id"] != "LF-SHORT"]
        def nested(key):
            vals = [r["trace_summary"].get(key) for r in rows
                    if isinstance(r["trace_summary"].get(key), (int, float))]
            return round(statistics.mean(vals), 4) if vals else None

        report["summary"][group] = dict(
            n=len(rows), coverage=avg(rows, "coverage"),
            citation_support=avg(rows, "citation_support"),
            delegation_rate=round(sum(r["delegated"] for r in rows) / len(rows), 4),
            patched_runs=sum(r["patched"] for r in rows),
            # Trace 取证
            trace_ids_unique=len({r["trace_id"] for r in rows}),
            trace_version_matches=sum(r["trace_version"] == runtime_fp for r in rows),
            completion_trace_present=sum(bool(r["completion_trace"]) for r in rows),
            usage_covered=nested("usage_covered"),
            avg_duration_ms=nested("duration_ms"),
            llm_calls=nested("llm_calls"),
            tool_calls=nested("tool_calls"),
        )
    report["short_control"] = [
        dict(group=r["group"], delegated=r["delegated"], coverage=r["coverage"])
        for r in report["runs"] if r["task_id"] == "LF-SHORT"
    ]
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"abc -> {out}")
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
