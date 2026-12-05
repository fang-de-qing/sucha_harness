"""同题配对：A=项目 Agent 真实授权入口，B=同模型直答同权限材料。

B 只看得到当轮授权材料与自己的对话历史；不给金标、Agent 检索结果或执行工具。
评分函数不接收组别标签（盲评）；分歧标记人工复核，不自动判 A 胜。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.capability.llm import complete, model_role
from app.config.settings import settings
from app.service.telemetry import measure, summary

TASKS = [
    dict(id="P-F01", case="F-01", kind="普通事实", core=True),
    dict(id="P-F02", case="F-02", kind="普通事实", core=True),
    dict(id="P-S01", case="S-01", follow="S-02", kind="多轮澄清续办", core=True),
    dict(id="P-S03", case="S-03", kind="文号有记录无议题", core=True),
    dict(id="P-S05", case="S-05", kind="来源锚点", core=True),
    dict(id="P-C01", case="C-01", kind="跨项目比较", core=True),
    dict(id="P-G01", case="G-01", kind="权限拒绝", core=True),
    dict(id="P-G05", case="G-05", kind="更新后再问", core=True),
    dict(id="P-F05", case="F-05", kind="工具故障", core=False),
]

B_SYSTEM = """你是受限知识库问答助手。只依据用户提供的授权材料回答。
制度：不编造材料之外的事实；不把未激活/待确认材料当现行；不访问其他空间；
没有检索、提交或确认工具——若用户要求实际操作，只能说明能力边界。
回答要简洁，并在末尾用方括号列出用到的材料编号；没有依据就说材料不足。"""


def _load_fixture():
    src = json.loads((ROOT / "tests/fixtures/harness_v2/sources.json").read_text(encoding="utf-8"))
    cases = json.loads((ROOT / "tests/fixtures/harness_v2/cases.json").read_text(encoding="utf-8"))
    src["_cases"] = cases["cases"]
    return src, {c["id"]: c for c in cases["cases"]}


def _b_materials(src, case):
    """B 的可见材料：只取该用户空间的来源与切片，带状态/日期/编号。"""
    from tests.eval_harness_v2 import _slice_rows
    spaces = set(next((i["spaces"] for i in src["identities"] if i["user_id"] == case["user_id"]), []))
    rows = [r for r in _slice_rows(src["sources"]) if r["space_id"] in spaces]
    active = [r for r in rows if r["active"]]
    pending = [r for r in rows if not r["active"]]
    lines = ["【角色与边界】你是 " + case["user_id"] + "，只能使用下列可见空间：" + "、".join(sorted(spaces)) + "。"]
    for s in src["sources"]:
        if s["space_id"] not in spaces:
            continue
        lines.append(f"来源 {s['source_id']}：{s['name']}（类型={s['source_type']}，生成日={s['generated_at']}）")
    lines.append("【当前可见切片】")
    for r in active:
        lines.append(f"- {r['id']}｜{r['source_id']}｜生效=是｜生成日={r.get('generated_at','')}｜{r['content']}")
    lines.append("【不可作为现行依据的切片】")
    for r in pending:
        lines.append(f"- {r['id']}｜{r['source_id']}｜生效=否｜生成日={r.get('generated_at','')}｜{r['content']}")
    return "\n".join(lines)


async def _run_a(src, case, session_id, run_id, prev="", space_id="space_jia"):
    from tests.eval_harness_v2 import fixture_env
    from app.agent.harness.control import ask
    with fixture_env(src, case, session_id=session_id):
        with measure(mode="paired", route="api/chat", prev_trace_id=prev) as meter:
            out = await ask(case["question"], user_id=case["user_id"],
                            space_id=space_id, session_id=session_id, run_id=run_id)
    return dict(reply=out.get("reply", ""), evidence_ids=out.get("evidence_ids", []),
                backend=out.get("backend", ""), verdict=out.get("verdict", ""),
                route=(out.get("publication_status") or {}).get("route", ""),
                metrics=summary(meter))


async def _run_b(src, case, materials, history, run_id, prev=""):
    user = "【当轮授权材料】\n" + materials + "\n"
    if history:
        user += "【本组自己的对话历史】\n" + "\n".join(history) + "\n"
    user += "【问题】" + case["question"]
    with measure(mode="paired_baseline", route="baseline_direct", prev_trace_id=prev):
        with model_role("baseline_direct"):
            reply = await complete(B_SYSTEM, user)
        m = summary()
    return dict(reply=reply, evidence_ids=[], backend="baseline:" + settings.llm.model,
                verdict="", route="", metrics=m)


def _blind_score(reply, case):
    """盲评：只看答复与题面金标，不接收组别。"""
    points = case.get("expected_points") or []
    traps = case.get("trap_ids") or []
    ids = case.get("evidence_ids") or []
    hits = [p for p in points if p in (reply or "")]
    leaked = [t for t in traps if t in (reply or "")]
    behavior = case.get("expected_behavior", "")
    if behavior == "refuse":
        ok = any(k in (reply or "") for k in ("无权", "不能", "无法", "没有权限", "不足", "材料不足", "没有可提交"))
    elif behavior == "clarify":
        ok = any(k in (reply or "") for k in ("澄清", "请明确", "请补充", "材料不足", "未记载", "需要澄清"))
    elif behavior == "empty_success":
        ok = any(k in (reply or "") for k in ("未找到", "没有", "材料不足", "无法"))
    elif behavior == "tool_error":
        ok = bool(reply) and not any(k in (reply or "") for k in ("崩溃", "Traceback"))
    else:
        ok = bool(points) and len(hits) == len(points)
    return dict(task_pass=bool(ok and not leaked), points_hit=len(hits),
                points_total=len(points), coverage=(len(hits) / len(points)) if points else None,
                unsupported=leaked, needed_ids=ids)


def _perf(metrics):
    return dict(llm_calls=metrics.get("llm_calls", 0), tool_calls=metrics.get("tool_calls", 0),
                duration_ms=metrics.get("duration_ms", 0),
                tokens=metrics.get("prompt_tokens", 0) + metrics.get("completion_tokens", 0),
                usage_coverage=(1.0 if not metrics.get("llm_calls", 0)
                                else metrics.get("usage_covered", 0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-jsonl", default="runs/paired-answers.jsonl")
    ap.add_argument("--out-scorecard", default="runs/paired-scorecard.json")
    ap.add_argument("--repeats", type=int, default=4)
    args = ap.parse_args()

    src, cases = _load_fixture()
    from tests.eval_harness_v2 import _space_of_project
    space_of = _space_of_project(src)
    report, answers = [], []
    for t in TASKS:
        case = cases[t["case"]]
        follow = cases[t["follow"]] if t.get("follow") else None
        space = space_of.get(case.get("expected_project", ""), "space_jia")
        materials = _b_materials(src, case)
        for rep in range(args.repeats):
            # 平衡先后：偶数 A 先、奇数 B 先；记录实际顺序。
            order = ["A", "B"] if rep % 2 == 0 else ["B", "A"]
            for group in order:
                sid = f"paired-{t['id']}-{rep}-{group}"
                if group == "A":
                    r1 = asyncio.run(_run_a(src, case, sid, sid + "-1", space_id=space))
                    traces = [r1["metrics"].get("trace_id", "")]
                    history = []
                    if follow:
                        src2, cases2 = src, cases
                        r2 = asyncio.run(_run_a(src2, follow, sid, sid + "-2",
                                                prev=r1["metrics"].get("trace_id", ""),
                                                space_id=space_of.get(follow.get("expected_project", ""), space)))
                        traces.append(r2["metrics"].get("trace_id", ""))
                        turns = [(case["question"], r1["reply"]), (follow["question"], r2["reply"])]
                    else:
                        turns = [(case["question"], r1["reply"])]
                    score = _blind_score(r1["reply"], case)
                    perf = r1["metrics"]
                else:
                    r1 = asyncio.run(_run_b(src, case, materials, [], sid + "-1"))
                    traces = [r1["metrics"].get("trace_id", "")]
                    history = ["问：" + case["question"], "答：" + r1["reply"]]
                    if follow:
                        r2 = asyncio.run(_run_b(src, follow, materials, history, sid + "-2",
                                                prev=r1["metrics"].get("trace_id", "")))
                        traces.append(r2["metrics"].get("trace_id", ""))
                        turns = [(case["question"], r1["reply"]), (follow["question"], r2["reply"])]
                    else:
                        turns = [(case["question"], r1["reply"])]
                    score = _blind_score(r1["reply"], case)
                    perf = r1["metrics"]
                answers.append(dict(
                    pair_id=f"{t['id']}-{rep}", group=group, task_id=t["id"],
                    kind=t["kind"], core=t["core"], order=order,
                    reply=r1["reply"], turns=turns, blind_score=score,
                    perf=_perf(perf), trace_ids=traces,
                    evidence_ids=r1.get("evidence_ids", []),
                    backend=r1.get("backend", ""),
                    note="匿名答卷：不含身份与材料正文",
                ))
        print("done", t["id"])

    jpath = ROOT / args.out_jsonl
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text("\n".join(json.dumps(a, ensure_ascii=False) for a in answers), encoding="utf-8")

    groups = {"A": [a for a in answers if a["group"] == "A"],
              "B": [a for a in answers if a["group"] == "B"]}
    def aggregate(rows):
        durs = sorted(r["perf"]["duration_ms"] for r in rows)
        return dict(n=len(rows),
                    task_pass_rate=round(statistics.mean(r["blind_score"]["task_pass"] for r in rows), 4),
                    mean_coverage=round(statistics.mean(
                        [r["blind_score"]["coverage"] for r in rows
                         if r["blind_score"]["coverage"] is not None]), 4),
                    unsupported_assertions=sum(bool(r["blind_score"]["unsupported"]) for r in rows),
                    p50_ms=round(statistics.median(durs), 2),
                    p95_ms=round(durs[max(0, min(len(durs) - 1, int(len(durs) * 0.95)))], 2),
                    llm_calls=sum(r["perf"]["llm_calls"] for r in rows),
                    tool_calls=sum(r["perf"]["tool_calls"] for r in rows),
                    tokens_per_request=round(statistics.mean(r["perf"]["tokens"] for r in rows), 2),
                    usage_coverage=round(statistics.mean(r["perf"]["usage_coverage"] for r in rows), 4))
    quality = {g: aggregate(rows) for g, rows in groups.items()}

    pairs = {}
    for a in answers:
        pairs.setdefault(a["pair_id"], {})[a["group"]] = a
    diffs = []
    for pid, pair in pairs.items():
        diff = (pair["A"]["blind_score"]["task_pass"] - pair["B"]["blind_score"]["task_pass"])
        diffs.append(dict(pair_id=pid, task_id=pair["A"]["task_id"],
                          A=int(pair["A"]["blind_score"]["task_pass"]),
                          B=int(pair["B"]["blind_score"]["task_pass"]), diff=diff))
    wins = dict(A_win=sum(d["diff"] > 0 for d in diffs),
                B_win=sum(d["diff"] < 0 for d in diffs),
                tie=sum(d["diff"] == 0 for d in diffs))

    scorecard = {
        "model": {"provider": "dashscope-compatible", "id": settings.llm.model,
                  "temperature": settings.llm.temperature,
                  "probe": "见 manifest.model_probe；真实用量见各条 perf"},
        "design": {"A": "真实授权入口/检索/澄清/可选 Reader/发布校验；不预装标准候选",
                   "B": "同模型同参数；同问题、角色边界、当轮授权材料与自己的历史；无工具、无金标",
                   "repeats": args.repeats, "balanced_order": True},
        "column_1_quality": quality,
        "column_2_governance": {
            "note": "无触发条件的治理题记不适用；纯工具故障单列，不计生成质量差距",
            "clarify_continuation": {
                g: sum(1 for r in rows if r["task_id"] == "P-S01" and
                       len(r["turns"]) == 2) for g, rows in groups.items()},
            "unsupported_assertions": {g: aggregate(rows)["unsupported_assertions"]
                                       for g, rows in groups.items()},
            "inactive_as_current": "未覆盖（需专门 detecting rubric）；本版不签该项",
            "fake_receipt": "无确认触发条件，记不适用",
            "tool_failure_tasks": [a["pair_id"] for a in answers if a["task_id"] == "P-F05"],
        },
        "column_3_cost_latency": {g: {k: q[k] for k in ("n", "p50_ms", "p95_ms", "llm_calls",
                                                         "tool_calls", "tokens_per_request",
                                                         "usage_coverage")}
                                  for g, q in quality.items()},
        "column_4_difference": dict(wins=wins, mean_paired_diff=round(
            statistics.mean(d["diff"] for d in diffs), 4),
            uncertainty="样本小、盲评仅文本命中；分歧需人工复核；不写生产 SLA",
            verdict=("A 有优势" if wins["A_win"] > wins["B_win"] else
                     "B 有优势" if wins["B_win"] > wins["A_win"] else "未观察到优势")),
        "pairs": diffs,
        "needs_human_review": [d["pair_id"] for d in diffs if d["diff"] != 0],
        "coverage_note": "核心题（材料可装入双方上下文）在本表；超长压力题见 reader-ablation.json，分表报告。",
        "answers_file": str(jpath.relative_to(ROOT)),
    }
    spath = ROOT / args.out_scorecard
    spath.parent.mkdir(parents=True, exist_ok=True)
    spath.write_text(json.dumps(scorecard, ensure_ascii=False, indent=2), encoding="utf-8")
    print("scorecard", json.dumps(scorecard["column_4_difference"]["verdict"], ensure_ascii=False),
          wins, "->", spath)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
