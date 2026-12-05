"""评测编排：跑全量测试集 → 三维判定 → 汇总报告。

三维判定对应 AI 六模块里的"质量标准与验收样本"：
- 答案正确：expected_points 作为子串都出现在回答里；
- 行为正确：澄清/拒答/作答与 expected_behavior 一致；
- 证据正确：命中的证据 ID 集合与期望一致，且没用陷阱 ID。
不用语义打分（没模型也能跑），判定规则确定、可复现、可核对。
"""

from __future__ import annotations

import json
import logging
from uuid import uuid4

from app.agent.workflow.pipeline import run_workflow
from app.capability.knowledge_store import get_store
from app.config.settings import settings
from app.model.contracts import CaseResult, EvalReport, TestCase

logger = logging.getLogger(__name__)


def load_cases() -> list[TestCase]:
    with settings.paths.cases_file.open(encoding="utf-8") as f:
        return json.load(f)


def judge(case: TestCase, state: dict) -> CaseResult:
    reply = state.get("reply", "")
    evidence_ids = [i["id"] for i in state.get("evidence", [])]
    used = set(evidence_ids)
    trap = set(case["trap_ids"])

    answer_ok = all(p in reply for p in case["expected_points"])
    behavior_ok = (
        (case["expected_behavior"] == "answer" and "需要澄清：" not in reply)
        or (case["expected_behavior"] == "clarify" and "需要澄清：" in reply)
        or (case["expected_behavior"] == "refuse" and ("无法" in reply or "拒绝" in reply))
    )
    evidence_ok = set(case["evidence_ids"]) <= used and not (used & trap)

    return CaseResult(
        case_id=case["id"],
        scenario=case["scenario"],
        answer_ok=answer_ok,
        behavior_ok=behavior_ok,
        evidence_ok=evidence_ok,
        backend=state.get("backend", "unknown"),
        reply=reply,
        evidence_used=evidence_ids,
        filtered_out=state.get("filtered_out", []),
        clarify_reason=state.get("clarify_reason", ""),
    )


async def evaluate(label: str, *, cases: list[TestCase] | None = None) -> EvalReport:
    cases = cases or load_cases()
    results: list[CaseResult] = []
    facts_total = sum(len(c["expected_points"]) for c in cases)
    facts_hit = 0
    behavior_ok = 0
    evidence_ok = 0
    leak = 0
    stale = 0

    for case in cases:
        state = await run_workflow(uuid4().hex[:8], case["question"])
        r = judge(case, state)
        results.append(r)
        facts_hit += sum(1 for p in case["expected_points"] if p in r.reply)
        behavior_ok += int(r.behavior_ok)
        evidence_ok += int(r.evidence_ok)
        # 以"实际用在回答里的证据"为准，不以过滤痕迹为准：
        # 过滤痕迹只说明拦住了什么，串味/用旧版本要看最终引用了什么。
        used = set(r.evidence_used)
        projects = {i["id"]: i["project"] for i in get_store().load()}
        statuses = {i["id"]: i["status"] for i in get_store().load()}
        leak += int(
            any(
                projects.get(eid, "general") not in (case["expected_project"], "general")
                for eid in used
            )
        )
        stale += int(any(statuses.get(eid) == "deprecated" for eid in used))

    report = EvalReport(
        label=label,
        total=len(cases),
        passed=sum(1 for r in results if r.passed),
        facts_hit=facts_hit,
        facts_total=facts_total,
        behavior_ok=behavior_ok,
        evidence_ok=evidence_ok,
        cross_project_leak=leak,
        stale_used=stale,
        results=results,
    )
    logger.info("评测 %s: %s", label, report.summary())
    return report
