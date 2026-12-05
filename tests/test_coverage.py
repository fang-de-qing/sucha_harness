"""P1 复合题事项覆盖：缺项识别 + 明示待确认，不补造事实。"""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.agent.harness.coverage import question_aspects, missing_aspects


class CoverageTest(unittest.TestCase):
    def test_single_question_is_not_split(self):
        self.assertEqual(question_aspects("甲项目预算是多少？"), [])
        self.assertEqual(question_aspects("几天提审？"), [])

    def test_compound_question_splits_into_aspects(self):
        self.assertEqual(question_aspects("几天提审、例外由谁批？"),
                         ["几天提审", "例外由谁批"])

    def test_partial_coverage_reports_only_missing_aspect(self):
        evidence = [dict(topic="提审时限", content="一般须提前三个工作日提审。")]
        self.assertEqual(missing_aspects("几天提审、例外由谁批？", evidence),
                         ["例外由谁批"])

    def test_full_coverage_reports_nothing(self):
        evidence = [
            dict(topic="提审时限", content="一般须提前三个工作日提审。"),
            dict(topic="例外审批", content="例外情况由项目负责人批准。"),
        ]
        self.assertEqual(missing_aspects("几天提审、例外由谁批？", evidence), [])

    def test_answer_step_appends_pending_aspect_without_inventing_fact(self):
        from app.agent.harness.control import answer_step

        state = dict(
            question="几天提审、例外由谁批？",
            sufficient=True,
            clarify_reason="",
            evidence=[dict(id="V-1", topic="提审时限", content="提前三个工作日提审。",
                           source="doc", updated_at="2026-01-01", document_generated_at="2026-01-01")],
            missing_aspects=["例外由谁批"],
        )
        fake = {"reply": "提前三个工作日提审 [V-1]", "backend": "llm:qwen-flash"}
        with patch("app.agent.workflow.answer.answer_node", new=AsyncMock(return_value=fake)):
            asyncio.run(answer_step(state))
        self.assertIn("V-1", state["reply"])
        self.assertIn("例外由谁批 待确认", state["reply"])
        # 没给人名——待确认只说缺什么
        self.assertNotIn("负责人批准", state["reply"])


if __name__ == "__main__":
    unittest.main()
