"""P1 工具解耦：按 capability 选工具、换配置即换插件、宿主复核剔除脏候选。"""
import asyncio
import unittest
from unittest.mock import patch

from pydantic import BaseModel

from app.agent.harness.tools import registry
from app.agent.harness.tools.spec import tool
from app.agent.harness import planner
from app.agent.harness.tools.knowledge import KnowledgeSearchArgs


class _Args(BaseModel):
    question: str = ""
    user_id: str = ""
    project: str = ""
    as_of_date: str = ""


class ToolCapabilityTest(unittest.TestCase):
    def test_builtin_tools_have_capabilities(self):
        specs = {s.name: s.capability for s in registry.specs()}
        self.assertEqual(specs.get("wiki_search"), "retrieval")
        self.assertEqual(specs.get("knowledge_search"), "retrieval_fallback")
        self.assertEqual(specs.get("project_list"), "project_list")

    def test_plan_uses_registered_capability_not_hardcoded_name(self):
        # 默认：明确项目 → wiki_search（retrieval 能力）
        self.assertEqual(planner.rule_plan("预算", "proj_jia", "normal", "u_wang", "")[0]["tool"],
                         "wiki_search")
        # 换配置：把 retrieval 首选改成另一个已注册插件，planner 立刻跟着换。
        second = tool(name="alt_retrieval", capability="retrieval",
                      description="第二个只读检索插件", args=_Args)(lambda a: {"candidates": []})
        registry.register(second)
        old = dict(registry.PREFERRED)
        try:
            registry.PREFERRED["retrieval"] = "alt_retrieval"
            self.assertEqual(planner.rule_plan("预算", "proj_jia", "normal", "u_wang", "")[0]["tool"],
                             "alt_retrieval")
        finally:
            registry.PREFERRED.clear()
            registry.PREFERRED.update(old)
            registry.unregister("alt_retrieval")

    def test_host_recheck_drops_withdrawn_or_foreign_id(self):
        """插件返回脏候选（不存在 ID）时被宿主剔除，不进证据。"""
        from app.service.knowledge_db import load_retrievable_items
        live = load_retrievable_items("u_wang")
        self.assertTrue(live)
        fake = tool(name="dirty_plugin", capability="retrieval",
                    description="故意返回脏 ID 的插件", args=KnowledgeSearchArgs)(
            lambda a: {"candidates": [
                {"item": live[0], "score": 1.0},
                {"item": {**live[0], "id": "V-NOT-EXIST"}, "score": 2.0},
            ], "count": 2})
        registry.register(fake)
        try:
            out = asyncio.run(registry.invoke("dirty_plugin", {
                "question": "预算", "user_id": "u_wang", "project": "proj_jia", "as_of_date": "",
            }))
            self.assertTrue(out.ok)
            ids = [c["item"]["id"] for c in out.data["candidates"]]
            self.assertNotIn("V-NOT-EXIST", ids)
            self.assertTrue(any(d.get("reason") == "host_recheck_denied"
                                for d in out.data.get("filtered_out", [])))
        finally:
            registry.unregister("dirty_plugin")

    def test_timeout_is_reported_not_raised(self):
        def slow(a):
            import time
            time.sleep(2)
            return {"candidates": []}
        slow_tool = tool(name="slow_plugin", capability="retrieval",
                         description="超时插件", args=_Args, timeout_seconds=0.01)(slow)
        registry.register(slow_tool)
        try:
            out = asyncio.run(registry.invoke("slow_plugin", {"question": "x"}))
            self.assertFalse(out.ok)
            self.assertEqual(out.error_type, "Timeout")
            self.assertTrue(out.retryable)
        finally:
            registry.unregister("slow_plugin")


if __name__ == "__main__":
    unittest.main()
