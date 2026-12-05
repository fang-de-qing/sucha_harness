"""证据补全子 Agent：先验机制的失败断言。

按《证据补全子Agent-设计与测试方案.md》第4节：
- 待答项只在有真实缺口时产生；不是预填答案，不靠"该项"关键词机械委派；
- 已取到但成文漏项 → 判为成文遗漏，不再次委派，从有效证据补原句；
- 资料真缺与预算用尽分开说；否定/例外条件不得丢；
- 三态配置默认 baseline（禁用补证），短对照不委派。
模型一律用固定草稿替身，不调用真实网关。
"""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.support.longform_env import longform_env

TASKS = json.loads((ROOT / "tests/fixtures/harness_longform/tasks.json").read_text(encoding="utf-8"))


def _task(tid: str) -> dict:
    return next(t for t in TASKS["tasks"] if t["id"] == tid)


def _draft(body: str, refs: list[str]) -> str:
    return json.dumps({"类型": "回答", "answered": True, "证据ID": refs, "正文": body},
                      ensure_ascii=False)


@contextmanager
def fixed_draft(body: str, refs: list[str]):
    async def _fake(system, user, *a, **k):
        return _draft(body, refs)
    with patch("app.agent.workflow.answer.complete", side_effect=_fake):
        yield


def _ask(task: dict, *, mode: str = "coverage_only", draft: str | None = None,
         refs: list[str] | None = None, first_read_pages: int = 1):
    from app.agent.harness.control import ask
    cm = patch.dict("os.environ", {
        "HARNESS_EVIDENCE_COMPLETION_MODE": mode,
        "HARNESS_FIRST_READ_PAGES": str(first_read_pages),
    })
    with longform_env(task), cm:
        if draft is None:
            return asyncio.run(ask(task["question"], user_id="u_jia",
                                   space_id="space_jia", run_id="ec-test"))
        with fixed_draft(draft, refs or []):
            return asyncio.run(ask(task["question"], user_id="u_jia",
                                   space_id="space_jia", run_id="ec-test"))


class AnswerItemsContract(unittest.TestCase):
    def test_items_have_status_and_support_locations(self):
        """待答项必须有标识/对象/必答/状态/支持片段与位置；引用编号存在≠已支持。"""
        from app.agent.harness.coverage import build_answer_items
        task = _task("LF-02")
        from tests.support.longform_env import build_rows
        rows = build_rows(task)
        items = build_answer_items(task["question"], rows[:1])  # 只给甲方七成
        self.assertTrue(items)
        first = items[0]
        for key in ("id", "aspect", "required", "status", "support_ids", "locations"):
            self.assertIn(key, first)
        self.assertIn(first["status"], ("supported", "not_retrieved", "conflict",
                                        "material_absent", "needs_choice"))
        # 有引用编号但正文没有合并比例 → 不能标成"已支持"
        self.assertNotEqual(first["status"], "supported")

    def test_missing_value_not_prefilled_into_item(self):
        """待答项不含预计数值——不能把 7:3 写进任务再让 Worker 复述。"""
        from app.agent.harness.coverage import build_answer_items
        from tests.support.longform_env import build_rows
        task = _task("LF-02")
        items = build_answer_items(task["question"], build_rows(task)[:1])
        blob = json.dumps(items, ensure_ascii=False)
        self.assertNotIn("7:3", blob)


class DraftCoverageContract(unittest.TestCase):
    def test_already_complete_no_delegation(self):
        """首读有两侧与合并比例 → Worker 0 次，答出 7:3 并保留引用。"""
        ans = _ask(_task("LF-02"), mode="coverage_only", first_read_pages=2,
                   draft="两份附件合并后结算比例为7:3。", refs=["KB-LF2-001", "KB-LF2-002"])
        self.assertIn("7:3", ans["reply"])
        self.assertFalse((ans.get("supplement") or {}).get("delegated", False))

    def test_draft_omits_known_fact_patched_from_evidence(self):
        """已取到但成文漏项（LF-02 失败轮次）：判成文遗漏，不再委派，从原句补齐。"""
        ans = _ask(_task("LF-02"), mode="coverage_only", first_read_pages=2,
                   draft="甲方负责该项的结算比例为七成，即70%。",
                   refs=["KB-LF2-001", "KB-LF2-002"])
        coverage = ans.get("draft_coverage") or {}
        self.assertTrue(coverage.get("patched"), coverage)
        self.assertEqual(coverage.get("miss_stage"), "answer")
        self.assertIn("7:3", ans["reply"])
        self.assertTrue((ans.get("supplement") or {}).get("delegated", False) is False)
        # 补句必须带合法引用，不能凭空生成
        self.assertIn("KB-LF2-002", ans["reply"])

    def test_absent_vs_budget_exhausted_phrasing(self):
        """材料未载 ≠ 尚未核实；两者都不得猜人名。"""
        from app.agent.harness.coverage import supplement_outcome_text
        absent = supplement_outcome_text("not_in_materials", "审批人")
        budget = supplement_outcome_text("budget_exhausted", "审批人")
        self.assertIn("未载", absent)
        self.assertIn("尚未核实", budget)
        for text in (absent, budget):
            self.assertNotIn("陈安", text)

    def test_negation_and_condition_kept(self):
        """否定与例外：3% 与 8月30日 条件都在，不套用普通项目。"""
        task = _task("LF-03")
        ans = _ask(task, mode="coverage_only", first_read_pages=2,
                   draft="返点为3%，但8月30日及之后签署的合同不适用。",
                   refs=["KB-LF3-001", "KB-LF3-002"])
        self.assertIn("3%", ans["reply"])
        self.assertIn("8月30日", ans["reply"])


class DelegationContract(unittest.TestCase):
    def test_baseline_default_disables_supplement(self):
        """生产默认 baseline：三态配置必须显式开启，不因篇幅/关键词机械委派。"""
        from app.config import rollout
        with patch.dict("os.environ", {}, clear=False):
            os_env = dict(__import__("os").environ)
            os_env.pop("HARNESS_EVIDENCE_COMPLETION_MODE", None)
            with patch.dict("os.environ", os_env, clear=True):
                self.assertEqual(rollout.evidence_completion_mode(), "baseline")
                self.assertFalse(rollout.supplement_enabled())

    def test_short_control_never_delegates(self):
        from app.agent.harness.control import ask
        from tests.support.longform_env import longform_env
        short = TASKS["short_control"]
        with longform_env(short), patch.dict(
                "os.environ", {"HARNESS_EVIDENCE_COMPLETION_MODE": "coverage_plus"}):
            ans = asyncio.run(ask(short["question"], user_id="u_jia",
                                  space_id="space_jia", run_id="ec-short"))
        self.assertFalse((ans.get("supplement") or {}).get("delegated", False))
        self.assertIn("季结", ans["reply"])

    def test_real_gap_with_cursor_delegates_once(self):
        """有未取到项 + 未查游标 → 一次委派补证，返回原句与定位。"""
        ans = _ask(_task("LF-02"), mode="coverage_plus")
        sup = ans.get("supplement") or {}
        self.assertTrue(sup.get("delegated"), ans.get("reply"))
        self.assertLessEqual(sup.get("steps", 0), 3)
        self.assertIn("7:3", ans["reply"])
        self.assertEqual(sup.get("stop_reason"), "gaps_resolved")
        self.assertEqual(sup.get("notes"), [])
        self.assertEqual(sup.get("still_missing"), [])

    def test_groups_share_same_first_read(self):
        """A/B/C 首读内容必须相同——首读页大小不再随补证开关变化。"""
        from app.config import rollout
        with patch.dict("os.environ", {"HARNESS_EVIDENCE_COMPLETION_MODE": "coverage_only"}):
            a = rollout.first_read_pages()
        with patch.dict("os.environ", {"HARNESS_EVIDENCE_COMPLETION_MODE": "coverage_plus"}):
            c = rollout.first_read_pages()
        self.assertEqual(a, c)


if __name__ == "__main__":
    unittest.main()
