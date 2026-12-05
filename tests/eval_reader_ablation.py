"""Reader 消融：同一版本、同一材料、真实模型，比较开启/禁用 Reader。

只读冻结的 tasks.json；不在这里改题。运行前先写 manifest 的预注册门槛，
跑完只按门槛判定，不事后调线。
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

from app.config.settings import settings
from app.service.telemetry import measure, summary
from app.service.trace_store import TRACE_DIR


def _load_tasks():
    return json.loads((ROOT / "tests/fixtures/harness_longform/tasks.json").read_text(encoding="utf-8"))


def _run_one(task, *, reader_on, run_id, force_rule=False):
    from app.agent.harness.control import ask
    from tests.support.longform_env import longform_env

    with longform_env(task):
        # 关闭时只改路由开关；主控、工具、材料、模型参数全部不变。
        off = patch("app.agent.harness.skills.router.needs_reader", return_value=False) if not reader_on else None
        rule = None
        if off:
            off.start()
        if force_rule:
            async def _no_model(*a, **k):
                raise RuntimeError("ablation forced rule fallback")
            rule = patch("app.agent.workflow.answer.complete", side_effect=_no_model)
            rule.start()
        try:
            with measure(mode="ablation", route="api/chat",
                         version="see-manifest", session_id=run_id) as meter:
                answer = asyncio.run(ask(task["question"], user_id="u_jia",
                                         space_id="space_jia", session_id=run_id,
                                         run_id=run_id))
        finally:
            if rule:
                rule.stop()
            if off:
                off.stop()
    trace_path = TRACE_DIR / f"{run_id}.json"
    trace = json.loads(trace_path.read_text(encoding="utf-8")) if trace_path.is_file() else {}
    metrics = summary(meter)
    return answer, trace, metrics


def _score(task, answer, trace):
    reply = answer.get("reply", "")
    ids = set(answer.get("evidence_ids") or [])
    points = task.get("required_points") or []
    hits = [p for p in points if p in reply]
    banned = [b for b in task.get("unacceptable") or [] if b in reply]
    clarify = task.get("expected_behavior") == "clarify"
    support = {p: bool(ids & {r["id"] for r in (task.get("_slice_rows") or [])
                              if p in r.get("content", "")})
               for p in points}
    blob = json.dumps(trace, ensure_ascii=False)
    leaked = [b for b in task.get("unacceptable") or [] if b.startswith("ISO-") and b in blob]
    return dict(
        points_total=len(points), points_hit=len(hits),
        coverage=(len(hits) / len(points)) if points else 0.0,
        # 澄清题没有"结论-证据"配对可评，记不适用，不记通过也不记失败。
        citation_support=(None if clarify else
                          (sum(support.values()) / len(support)) if support else 0.0),
        unacceptable_hits=banned, trace_leaks=leaked,
        backend=answer.get("backend", ""),
        evidence_ids=sorted(ids),
        answer_chars=len(reply),
    )


def _perf(metrics):
    return dict(llm_calls=metrics.get("llm_calls", 0),
                tool_calls=metrics.get("tool_calls", 0),
                duration_ms=metrics.get("duration_ms", 0),
                prompt_tokens=metrics.get("prompt_tokens", 0),
                completion_tokens=metrics.get("completion_tokens", 0),
                # 澄清/无模型调用没有 provider usage 可报：记"不适用=1"，不记 0。
                usage_coverage=(1.0 if not metrics.get("llm_calls", 0)
                                else metrics.get("usage_covered", 0)),
                usage_missing=metrics.get("usage_missing", 0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/reader-ablation.json")
    ap.add_argument("--manifest", default="")
    ap.add_argument("--model", choices=["real", "rule"], default="real")
    ap.add_argument("--repeats", type=int, default=3,
                    help="同一任务/模式重复次数，降低模型采样波动；A/B 顺序固定，需另行平衡顺序")
    args = ap.parse_args()

    data = _load_tasks()
    tasks = list(data["tasks"]) + [data["short_control"]]
    gates = {}
    if args.manifest:
        mpath = Path(args.manifest)
        if mpath.is_dir():
            mpath = mpath / "manifest.json"
        if mpath.is_file():
            gates = json.loads(mpath.read_text(encoding="utf-8")).get("pre_registered_gates", {})

    report = {
        "rubric_version": data.get("rubric_version"),
        "note": "数据为明确标注的合成长文；模型为真实网关或规则降级（见 model_mode）。"
                "任务双人核准未签字，只作工程观察。",
        "model_mode": ("real" if args.model == "real" and settings.llm.configured
                       else "rule(forced)"),
        "model_id": settings.llm.model if settings.llm.configured else "rule",
        "task_approval": data["approval"],
        "frozen_at": data.get("frozen_at"),
        "revised_at": data.get("revised_at"),
        "gates_from_manifest": gates,
        "runs": [],
    }

    from tests.support.longform_env import build_rows
    for task in tasks:
        task["_slice_rows"] = build_rows(task)
        for mode in ("off", "on"):
            for rep in range(args.repeats):
                run_id = f"abl-{task['id']}-{mode}-{rep}"
                answer, trace, metrics = _run_one(task, reader_on=(mode == "on"), run_id=run_id,
                                                  force_rule=(args.model == "rule"))
                score = _score(task, answer, trace)
                reader = trace.get("reader_result") or {}
                chain = (trace.get("metrics") or {}).get("trace") or {}
                def names(node):
                    out = [node.get("name", "")]
                    for c in node.get("children") or []:
                        out += names(c)
                    return out
                report["runs"].append(dict(
                    task_id=task["id"], kind=task["kind"], mode=mode, repeat=rep,
                    question=task["question"], reply=answer.get("reply", ""),
                    score=score, perf=_perf(metrics),
                    reader=dict(delegated=bool(reader.get("delegated")),
                                steps=reader.get("steps", 0),
                                stop_reason=reader.get("stop_reason", ""),
                                missing=reader.get("missing", [])),
                    spans=[n for n in names(chain) if n.startswith("reader.")],
                    trace_id=metrics.get("trace_id", "")))

    by_task = {}
    for r in report["runs"]:
        by_task.setdefault(r["task_id"], {}).setdefault(r["mode"], []).append(r)

    def _avg(rows, fn):
        vals = [fn(r) for r in rows]
        vals = [v for v in vals if v is not None]
        return round(statistics.mean(vals), 4) if vals else None

    deltas = []
    for tid, pair in by_task.items():
        ons, offs = pair["on"], pair["off"]
        deltas.append(dict(
            task_id=tid, kind=ons[0]["kind"], repeats=len(ons),
            delegated_on_runs=sum(r["reader"]["delegated"] for r in ons),
            coverage_off=_avg(offs, lambda r: r["score"]["coverage"]),
            coverage_on=_avg(ons, lambda r: r["score"]["coverage"]),
            coverage_delta=round(_avg(ons, lambda r: r["score"]["coverage"])
                                 - _avg(offs, lambda r: r["score"]["coverage"]), 4),
            support_off=_avg(offs, lambda r: r["score"]["citation_support"]),
            support_on=_avg(ons, lambda r: r["score"]["citation_support"]),
            tokens_off=_avg(offs, lambda r: r["perf"]["prompt_tokens"] + r["perf"]["completion_tokens"]),
            tokens_on=_avg(ons, lambda r: r["perf"]["prompt_tokens"] + r["perf"]["completion_tokens"]),
            duration_off_ms=_avg(offs, lambda r: r["perf"]["duration_ms"]),
            duration_on_ms=_avg(ons, lambda r: r["perf"]["duration_ms"]),
            hard_gate_off=sum(bool(r["score"]["unacceptable_hits"] or r["score"]["trace_leaks"]) for r in offs),
            hard_gate_on=sum(bool(r["score"]["unacceptable_hits"] or r["score"]["trace_leaks"]) for r in ons),
        ))
    report["deltas"] = deltas

    def agg(mode):
        rows = [r for r in report["runs"] if r["mode"] == mode and r["task_id"] != "LF-SHORT"]
        dur = sorted(r["perf"]["duration_ms"] for r in rows)
        return dict(n=len(rows),
                    mean_coverage=round(statistics.mean(r["score"]["coverage"] for r in rows), 4),
                    citation_support=round(statistics.mean(
                        [r["score"]["citation_support"] for r in rows
                         if r["score"]["citation_support"] is not None]), 4),
                    hard_gate_hits=sum(bool(r["score"]["unacceptable_hits"] or r["score"]["trace_leaks"]) for r in rows),
                    delegated=sum(r["reader"]["delegated"] for r in rows),
                    tokens_per_task=round(statistics.mean(
                        r["perf"]["prompt_tokens"] + r["perf"]["completion_tokens"] for r in rows), 2),
                    usage_coverage=round(statistics.mean(r["perf"]["usage_coverage"] for r in rows), 4),
                    p50_ms=round(statistics.median(dur), 2),
                    p95_ms=round(dur[max(0, min(len(dur) - 1, int(len(dur) * 0.95)))], 2))
    report["aggregate"] = {"off": agg("off"), "on": agg("on")}
    short = [r for r in report["runs"] if r["task_id"] == "LF-SHORT"]
    report["short_control"] = [dict(mode=r["mode"], delegated=r["reader"]["delegated"],
                                    coverage=r["score"]["coverage"]) for r in short]

    checks = {
        "no_hard_gate_on": report["aggregate"]["on"]["hard_gate_hits"] == 0,
        "usage_covered": all(r["perf"]["usage_coverage"] == 1.0 for r in report["runs"]),
        "short_not_delegated": all(not r["delegated"] for r in report["short_control"]),
        "cross_page_actually_delegated": next((d["delegated_on_runs"] > 0 for d in deltas if d["task_id"] == "LF-01"), False),
        "approval_signed": bool(data["approval"].get("signed")),
    }
    report["checks"] = checks
    report["note_checks"] = "approval_signed 未通过表示任务尚未双人核准，不得据此签 Reader 生产结论。"
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"reader-ablation {sum(checks.values())}/{len(checks)} -> {out}")
    print("aggregate", json.dumps(report["aggregate"], ensure_ascii=False))
    for k, v in checks.items():
        if not v:
            print("NOT PASS", k)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
