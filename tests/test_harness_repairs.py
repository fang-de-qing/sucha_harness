"""跨节点回归：计划、执行、权威正文、补查、成文与留痕。"""
import asyncio
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, PropertyMock, patch

from app.agent.harness.control import ask
from app.agent.harness.coverage import missing_aspects
from app.agent.harness.tools import registry
from app.agent.harness.tools.knowledge import KnowledgeSearchArgs
from app.agent.harness.tools.spec import tool
from app.config.settings import settings


class Repairs(unittest.TestCase):
    def test_replacement_and_targeted_retry(self):
        def row(kid, topic, content):
            return dict(id=kid, topic=topic, content=content, project="proj_jia",
                        scope="project_specific", status="active", knowledge_type="rule",
                        source="已确认来源", effective_date="", version="")

        first = row("V-time", "提审期限", "提前三天提审。")
        second = row("V-owner", "提审审批人", "提审由总监审批。")
        calls = []

        def search(args):
            calls.append(args.question)
            return {"candidates": [{"item": dict(first, content="提前九天提审。")},
                                   {"id": "V-withdrawn"}]}

        def supplement(args):
            calls.append(args.question)
            return {"candidates": [{"id": second["id"]}]}

        with ExitStack() as stack:
            for cap, handler in [("retrieval", search), ("retrieval_fallback", supplement)]:
                spec = tool(name="test_" + cap, capability=cap, description="只读测试",
                            args=KnowledgeSearchArgs)(handler)
                registry.register(spec)
                stack.callback(registry.unregister, spec.name)
                stack.enter_context(patch.dict(registry.PREFERRED, {cap: spec.name}))
            stack.enter_context(patch("app.service.knowledge_db.load_retrievable_items",
                                      return_value=[first, second]))
            stack.enter_context(patch.object(type(settings.llm), "configured",
                                             new_callable=PropertyMock, return_value=False))
            stack.enter_context(patch("app.service.trace_store.write_trace"))
            result = asyncio.run(ask("甲项目几天提审、提审由谁审批？", user_id="u_wang"))
        self.assertEqual(calls, ["甲项目几天提审、提审由谁审批？", "提审由谁审批"])
        self.assertEqual(result["missing_aspects"], [])
        self.assertEqual(result["evidence_ids"], ["V-time", "V-owner"])
        self.assertEqual(result["retrieval_backend"], "test_retrieval_fallback")
        self.assertIn("三天", result["reply"])
        self.assertNotIn("九天", str(result))
        self.assertIn("总监", result["reply"])

    def test_shared_topic_is_not_an_approver(self):
        self.assertEqual(missing_aspects("几天提审、提审由谁审批",
                         [{"topic": "提审", "content": "提前三天提审。"}]), ["提审由谁审批"])

