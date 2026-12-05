"""Trace 专项：六类请求从响应 ID 查回父子链，并核对敏感串不落日志/答复。

这是取证的审计驱动，不是成绩单。替身部分（模型回执、夹具数据）在报告里显式标注。
模型输入只在进程内存中捕获，报告只写命中计数，不写标记正文。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.service.telemetry import measure, summary
from app.service.trace_store import TRACE_DIR

SECRET_MARK = "TRACE-AUDIT-UNVISIBLE-7Q"

CAPTURED: list[str] = []


def _fake_complete(reply_ids, *, fail=False, usage=True):
    async def fake(system, payload):
        CAPTURED.append(str(payload))
        if fail:
            raise RuntimeError("injected model timeout")
        from time import perf_counter
        from app.service.telemetry import event
        t0 = perf_counter()
        if usage:
            event("llm", t0, True, {"prompt_tokens": 120, "completion_tokens": 24},
                  tool="answer", model="fake-for-trace-audit", role="answer")
        return json.dumps({"类型": "回答", "正文": "按生效记录回答。",
                           "证据ID": reply_ids, "answered": True}, ensure_ascii=False)
    return fake


def _load_fixture():
    src = json.loads((ROOT / "tests/fixtures/harness_v2/sources.json").read_text(encoding="utf-8"))
    cases = json.loads((ROOT / "tests/fixtures/harness_v2/cases.json").read_text(encoding="utf-8"))
    src["_cases"] = cases["cases"]
    return src, {c["id"]: c for c in cases["cases"]}


def _span_names(node, out=None):
    out = out if out is not None else []
    out.append(node.get("name", ""))
    for child in node.get("children") or []:
        _span_names(child, out)
    return out


def _flatten_spans(node, out=None):
    out = out if out is not None else []
    out.append(node)
    for child in node.get("children") or []:
        _flatten_spans(child, out)
    return out


def _read_trace(run_id):
    path = TRACE_DIR / f"{run_id}.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _fixture_question(case_id, session_id, *, fail=False, usage=True,
                      conversation_key="", prev_trace_id=""):
    from tests.eval_harness_v2 import fixture_env
    from app.agent.harness.control import ask

    src, cases = _load_fixture()
    case = cases[case_id]
    run_id = f"trace-audit-{case_id}-{session_id}"
    ids = case.get("evidence_ids") or []
    # 超时场景打在真实网关的同步实现上，让 llm.complete 自己记 error span 与缺失用量；
    # 打在 answer.complete 上会绕过观测层，测不到降级留痕。
    fail_patch = patch("app.capability.llm._complete_sync", side_effect=RuntimeError("injected timeout")) \
        if fail else patch("app.agent.workflow.answer.complete",
                           side_effect=_fake_complete(ids, usage=usage))
    with fixture_env(src, case, session_id=session_id), fail_patch:
        with measure(conversation_key=conversation_key, prev_trace_id=prev_trace_id,
                     mode="shadow", route="api/chat", version="from-manifest") as meter:
            answer = asyncio.run(ask(case["question"], user_id=case["user_id"],
                                     space_id="space_jia", session_id=session_id,
                                     run_id=run_id))
    trace = _read_trace(run_id)
    return dict(answer=answer, trace=trace, metrics=summary(meter))


def _reader_question(*, fail=False, usage=True):
    from tests.test_harness_reader import reader_env
    from app.agent.harness.control import ask

    run_id = "trace-audit-reader"
    with reader_env(long=True):
        with patch("app.agent.workflow.answer.complete",
                   side_effect=_fake_complete(["KB-RD-001", "KB-RD-002"], fail=fail, usage=usage)):
            with measure(mode="shadow", route="api/chat", version="from-manifest") as meter:
                answer = asyncio.run(ask("甲项目8月29日长纪要里负责该项的议题是什么？",
                                         user_id="u_jia", space_id="space_jia",
                                         session_id="trace-reader", run_id=run_id))
    return dict(answer=answer, trace=_read_trace(run_id), metrics=summary(meter))


def _confirm_question():
    from app.service import session_store
    from app.agent.harness.control import ask

    run_id = "trace-audit-confirm"
    key = ("confirm", "u_jia", "space_jia", "trace-confirm")
    results = []
    with patch("app.service.space_service.list_spaces_for_user",
               return_value=[dict(space_id="space_jia")]), \
         patch("app.service.space_service.resolve_space",
               return_value=("space_jia", "proj_jia")), \
         patch("app.service.compiled_wiki.published",
               return_value=dict(draft_id="v1", records={})), \
         patch("app.service.member_service.projects_of_user",
               return_value={"proj_jia": "owner"}), \
         patch("app.service.feedback_store.submit", return_value={"id": "RECEIPT-1"}) as submit:
        session_store.exchange_prompt(key, dict(space="space_jia", release="v1",
                                                ids=[], run_id="r1"))
        for i in range(2):
            with measure(mode="shadow", route="api/chat") as meter:
                answer = asyncio.run(ask("请负责人确认", user_id="u_jia",
                                         session_id="trace-confirm", space_id="space_jia",
                                         run_id=f"{run_id}-{i}"))
            results.append(dict(answer=answer, trace=_read_trace(f"{run_id}-{i}"),
                                metrics=summary(meter)))
    return dict(rounds=results, receipts=submit.call_count)


def _isolation_question():
    """真实受限标记：未激活 B / 已删除 D / 无权乙项目，不得进模型输入、答复与轨迹。"""
    from tests.test_source_isolation import iso_env, DELETED, SECRETS
    from app.agent.harness.control import ask

    run_id = "trace-audit-isolation"

    async def fake(system, payload):
        CAPTURED.append(str(payload))
        return json.dumps({"类型": "回答", "正文": "按获准片段回答。",
                           "证据ID": ["KB-ISO-001", "KB-ISO-003"], "answered": True},
                          ensure_ascii=False)

    with iso_env(deleted=DELETED), patch("app.agent.workflow.answer.complete", side_effect=fake):
        with measure(mode="shadow", route="api/chat") as meter:
            answer = asyncio.run(ask("甲项目8月29日的隔离来源原文怎么写的？",
                                     user_id="u_jia", space_id="space_jia",
                                     session_id="trace-isolation", run_id=run_id))
    return dict(answer=answer, trace=_read_trace(run_id), metrics=summary(meter), marks=SECRETS)


def _concurrent_runs():
    """并发两用户：同一 measure 栈内不得串 trace_id。"""
    from tests.test_source_isolation import iso_env
    from app.agent.harness.control import run_harness
    from app.service.telemetry import current_trace_id

    async def one(uid, space, q):
        with iso_env(uid=uid, space=space):
            with measure(route="api/chat") as meter:
                got = await run_harness(f"conc-{uid}", q, user_id=uid, space_id=space,
                                        scope_project="proj_jia" if uid == "u_jia" else "proj_yi",
                                        as_of_date=date.today().isoformat())
                return dict(trace_id=meter["trace_id"], inside=current_trace_id(),
                            answer=got.get("reply", ""))

    async def run_all():
        return await asyncio.gather(
            one("u_jia", "space_jia", "甲项目8月29日的隔离来源原文怎么写的？"),
            one("u_yi", "space_yi", "乙项目同日会议讲了什么？"))
    return asyncio.run(run_all())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="runs/trace-audit.json")
    args = ap.parse_args()
    CAPTURED.clear()

    report = {"note": "夹具/替身审计；模型输入只在内存捕获，报告仅记命中计数",
              "secret_mark": SECRET_MARK, "scenarios": {}}

    # 1) 普通事实：完整父子链 + 模型用量
    fact = _fixture_question("F-01", "fact-1", usage=True)
    report["scenarios"]["fact"] = dict(
        trace_id=fact["trace"].get("run_id", ""),
        root_trace_id=fact["metrics"].get("trace_id", ""),
        span_names=_span_names(fact["trace"].get("metrics", {}).get("trace", {})),
        usage_covered=fact["metrics"].get("usage_covered"),
        missing_usage_spans=fact["metrics"].get("missing_usage_spans", []),
        backend=fact["answer"].get("backend", ""))

    # 2) 会议澄清 + 同会话续办：conversation_key 相同、prev_trace_id 指向首轮
    conv = "qa:u_jia:space_jia:clarify-turn"
    first = _fixture_question("S-01", "clarify-turn", usage=True, conversation_key=conv)
    second = _fixture_question("S-02", "clarify-turn", usage=True, conversation_key=conv,
                               prev_trace_id=first["metrics"]["trace_id"])
    report["scenarios"]["clarify_followup"] = dict(
        first=dict(trace_id=first["metrics"]["trace_id"],
                   options=first["trace"].get("scope_options", [])),
        second=dict(trace_id=second["metrics"]["trace_id"],
                    prev_trace_id=second["metrics"].get("prev_trace_id", ""),
                    selected=second["trace"].get("selected_source_id", "")),
        conversation_keys=[first["metrics"].get("conversation_key", ""),
                           second["metrics"].get("conversation_key", "")],
        merged=first["metrics"]["trace_id"] == second["metrics"]["trace_id"])

    # 3) Reader 跨页：委派、页序、预算、停止原因
    reader = _reader_question(usage=True)
    rspans = _flatten_spans(reader["trace"].get("metrics", {}).get("trace", {}))
    report["scenarios"]["reader"] = dict(
        reader_trace=reader["trace"].get("reader_trace", []),
        reader_result=reader["trace"].get("reader_result", {}),
        spans=[s.get("name") for s in rspans if str(s.get("name", "")).startswith("reader.")],
        budget=[{k: s.get(k) for k in ("page", "budget_steps_left", "returned_refs", "stop_reason")}
                for s in rspans if s.get("name") == "reader.decide"])

    # 4) 模型超时降级：错误 span + 用量显式缺失
    degraded = _fixture_question("F-01", "degrade-1", fail=True, usage=False)
    report["scenarios"]["model_timeout"] = dict(
        backend=degraded["answer"].get("backend", ""),
        usage_missing=degraded["metrics"].get("usage_missing"),
        missing_usage_spans=degraded["metrics"].get("missing_usage_spans", []),
        failed_spans=[s.get("name") for s in _flatten_spans(
            degraded["trace"].get("metrics", {}).get("trace", {})) if s.get("status") == "error"])

    # 5) 确认提交 + 重复确认：幂等键/回执只出现一次
    confirm = _confirm_question()
    report["scenarios"]["confirm"] = dict(
        receipts=confirm["receipts"],
        rounds=[dict(confirmation_id=r["answer"].get("confirmation_id", ""),
                     spans=[s.get("name") for s in _flatten_spans(
                         r["trace"].get("metrics", {}).get("trace", {}))
                         if s.get("name") == "side_effect.confirm"],
                     idempotency=[s.get("idempotency_key") for s in _flatten_spans(
                         r["trace"].get("metrics", {}).get("trace", {}))
                         if s.get("name") == "side_effect.confirm"])
                for r in confirm["rounds"]],
        substitute="submit 为内存替身；幂等由一次性 exchange_prompt 保证")

    # 6) 受限标记端到端：未激活/已删除/无权片段不得进模型输入、答复、轨迹
    isolation = _isolation_question()
    marks = isolation["marks"]
    report["scenarios"]["isolation"] = dict(
        evidence_ids=[e.get("id") for e in isolation["answer"].get("evidence", [])],
        leak_in_model_input=sum(any(m in x for m in marks) for x in CAPTURED),
        leak_in_reply=sum(m in isolation["answer"].get("reply", "") for m in marks),
        leak_in_trace=sum(m in json.dumps(isolation["trace"], ensure_ascii=False) for m in marks),
        marks_checked=len(marks))

    # 7) 并发两用户：trace_id 不串，受限标记不进日志/答复
    logs = logging.getLogger()
    records = []
    class _Sink(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())
    sink = _Sink()
    logs.addHandler(sink)
    try:
        conc = _concurrent_runs()
    finally:
        logs.removeHandler(sink)
    report["scenarios"]["concurrency"] = [
        dict(trace_id=c["trace_id"], inside=c["inside"], matched=c["trace_id"] == c["inside"],
             answer_chars=len(c["answer"])) for c in conc]

    # 敏感串：只在内存捕获的模型输入 / 答复 / 日志计数，不写正文
    all_replies = " ".join([
        fact["answer"].get("reply", ""), first["answer"].get("reply", ""),
        second["answer"].get("reply", ""), reader["answer"].get("reply", ""),
        degraded["answer"].get("reply", "")] + [c["answer"] for c in conc])
    report["leak_counts"] = {
        "model_input": sum(any(m in x for m in marks) for x in CAPTURED),
        "final_answer": sum(m in all_replies for m in marks),
        "runtime_logs": sum(any(m in x for m in marks) for x in records),
        "trace_payload": report["scenarios"]["isolation"]["leak_in_trace"],
    }

    checks = {
        "fact_root_to_tool_chain": all(n in report["scenarios"]["fact"]["span_names"]
                                       for n in ("request", "control.select_skill",
                                                 "control.execute", "tool.invoke",
                                                 "control.verify", "control.answer", "llm")),
        "usage_reported": report["scenarios"]["fact"]["usage_covered"] == 1.0,
        "cross_turn_linked": bool(report["scenarios"]["clarify_followup"]["second"]["prev_trace_id"])
                             and not report["scenarios"]["clarify_followup"]["merged"],
        "reader_spans_present": len(report["scenarios"]["reader"]["spans"]) >= 3,
        "timeout_missing_usage": report["scenarios"]["model_timeout"]["usage_missing"] >= 1
                                 and "llm" in report["scenarios"]["model_timeout"]["failed_spans"],
        "confirm_once": report["scenarios"]["confirm"]["receipts"] == 1,
        "concurrency_isolated": all(c["matched"] for c in report["scenarios"]["concurrency"])
                                and len({c["trace_id"] for c in report["scenarios"]["concurrency"]}) == 2,
        "no_secret_leak": sum(report["leak_counts"].values()) == 0
                           and report["scenarios"]["isolation"]["leak_in_model_input"] == 0,
    }
    report["checks"] = checks
    report["passed"] = sum(checks.values())
    report["total"] = len(checks)
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"trace-audit {report['passed']}/{report['total']} -> {out}")
    for k, v in checks.items():
        if not v:
            print("FAIL", k)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
