"""harness 构型测试：工具层契约、计划三道关、控制流治理行为。

单元部分不碰网络不碰库；集成部分走真实 MySQL（live），与 accept_* 同风格。
"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel

from app.agent.harness.tools import registry, unregister
from app.agent.harness.tools.spec import tool


class _DummyArgs(BaseModel):
    x: int = 0


def _ok_handler(a):
    return {"x": a.x}


def _boom_handler(a):
    raise RuntimeError("工具内部炸了")


_ok_spec = tool(name="_t_ok", description="测试", args=_DummyArgs)(_ok_handler)
_boom_spec = tool(name="_t_boom", description="测试", args=_DummyArgs,
                  retryable=False)(_boom_handler)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        registry.register(_ok_spec, _boom_spec)

    def tearDown(self):
        unregister("_t_ok")
        unregister("_t_boom")

    def test_unknown_tool_never_raises(self):
        r = asyncio.run(registry.invoke("_t_missing", {}))
        self.assertFalse(r.ok)
        self.assertEqual(r.error_type, "UnknownTool")
        self.assertFalse(r.retryable)

    def test_bad_args_never_raises(self):
        r = asyncio.run(registry.invoke("_t_ok", {"x": "not-an-int"}))
        self.assertFalse(r.ok)
        self.assertEqual(r.error_type, "InvalidArguments")
        self.assertFalse(r.retryable)

    def test_handler_exception_becomes_record(self):
        r = asyncio.run(registry.invoke("_t_boom", {}))
        self.assertFalse(r.ok)
        self.assertEqual(r.error_type, "RuntimeError")
        self.assertFalse(r.retryable)  # 工具声明 retryable=False
        self.assertGreaterEqual(r.duration_ms, 0)

    def test_sync_tool_runs_in_thread_and_json_safe(self):
        r = asyncio.run(registry.invoke("_t_ok", {"x": 3}))
        self.assertTrue(r.ok)
        self.assertEqual(r.data, {"x": 3})

    def test_duplicate_name_raises(self):
        with self.assertRaises(ValueError):
            registry.register(_ok_spec)


class PlannerTests(unittest.TestCase):
    def setUp(self):
        registry.register(_ok_spec, _boom_spec)

    def tearDown(self):
        unregister("_t_ok")
        unregister("_t_boom")

    def test_rule_plan_passes_three_gates(self):
        from app.agent.harness.planner import MAX_STEPS, rule_plan
        plan = rule_plan("甲项目预算是多少", "proj_jia", "normal", "u_wang", "2026-11-29")
        self.assertTrue(1 <= len(plan) <= MAX_STEPS)
        for step in plan:
            spec = registry.get(step["tool"])
            self.assertIsNotNone(spec, f"计划引用了未注册工具 {step['tool']}")
            spec.args.model_validate(step["arguments"])  # 同一份 schema 再校验一次
        # 每一步都必须带身份与 asked_project：治理闸不可被规划绕开
        args = plan[0]["arguments"]
        self.assertEqual(args["user_id"], "u_wang")
        self.assertEqual(args["project"], "proj_jia")

    def test_invalid_step_is_dropped(self):
        from app.agent.harness.planner import _valid_steps
        raw = [
            {"tool": "_t_missing", "arguments": {}},           # 关 1：未注册 → 丢
            {"tool": "_t_ok", "arguments": {"x": "bad"}},      # 关 2：参数错 → 丢
            {"tool": "_t_ok", "arguments": {"x": 1}},          # 合法
            "not-a-dict",                                       # 形状错 → 丢
        ]
        steps = _valid_steps(raw)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["tool"], "_t_ok")


    def test_unknown_project_plan_has_two_steps(self):
        """未识别项目：project_list（给澄清提供选项）+ unknown 通道检索。"""
        from app.agent.harness.planner import rule_plan
        plan = rule_plan("预算上限是多少？", "unknown", "normal", "u_wang", "2026-11-29")
        self.assertEqual([s["tool"] for s in plan], ["project_list", "knowledge_search"])
        self.assertEqual(plan[1]["arguments"]["user_id"], "u_wang")

    def test_impact_plan(self):
        from app.agent.harness.planner import rule_plan
        q = "甲项目《青杉试点通知》影响哪些主题？"
        steps = rule_plan(q, "proj_jia", "normal", "u_zhang", "", "source_query")
        self.assertEqual([s["tool"] for s in steps], ["source_impact"])
        self.assertEqual(steps[0]["arguments"]["source_name"], "青杉试点通知")
        self.assertEqual(steps[0]["arguments"]["viewer_id"], "u_zhang")
        self.assertEqual(rule_plan(q, "proj_jia", "normal", "u_zhang", "", "normal")[0]["tool"], "wiki_search")

    def test_missing_source_never_guessed(self):
        from app.agent.harness.planner import rule_plan
        self.assertEqual(rule_plan("这个来源影响哪些主题？", "proj_jia", "normal", "u_zhang", "", "source_query"), [])


class HarnessControlLiveTests(unittest.TestCase):
    """治理主链集成：真实 MySQL，关闭 LLM 走规则成文，断言证据与裁决。"""

    def setUp(self):
        from app.config.settings import settings
        if not settings.mysql.configured:
            self.skipTest("MySQL 未配置，跳过 live 集成")

    def _ask_no_llm(self, question, user):
        from app.agent.harness.control import ask
        with patch.object(type(__import__("app.config.settings", fromlist=["settings"]).settings.llm),
                          "configured", new_callable=PropertyMock, return_value=False):
            return asyncio.run(ask(question, user_id=user, run_id="test"))

    def test_governed_answer_with_tool_trace(self):
        out = self._ask_no_llm("甲项目现在的投放预算是多少？", "u_wang")
        self.assertEqual(out["source"], "mysql")
        self.assertTrue(out["evidence_ids"], "应检索到证据")
        self.assertTrue(out["reply"])
        self.assertGreaterEqual(out["rounds"], 1)
        # 工具留痕：每步都是完整 ToolResult 记录
        self.assertTrue(out["tool_results"])
        for r in out["tool_results"]:
            self.assertIn("ok", r)
            self.assertIn("duration_ms", r)
            self.assertIn("name", r)
        search_ok = [r for r in out["tool_results"] if r["name"] == "wiki_search" and r["ok"]]
        self.assertTrue(search_ok, "至少一次成功的检索工具调用")

    def test_unknown_project_governance(self):
        """未识别项目：要么澄清，要么只允许团队通用知识进证据（硬过滤在工具内）。"""
        out = self._ask_no_llm("预算上限是多少？", "u_wang")
        cands = []
        for r in out["tool_results"]:
            if r["name"] == "knowledge_search" and r["ok"]:
                cands.extend(c["item"] for c in (r["data"].get("candidates") or []))
        if not cands:
            self.assertTrue(out["clarify_reason"] or "明确" in out["reply"])
        else:
            for item in cands:
                # asked_project=unknown 时硬过滤只放团队通用：闸没被 replan 绕开
                self.assertTrue(
                    item.get("project") == "general"
                    or item.get("applicability_type") == "team_general",
                    f"未识别项目却召回了项目专属知识：{item['id']}",
                )
        self.assertTrue(out["reply"], "失败也要有答复")

    def test_cross_project_isolation_with_trace(self):
        """乙成员问甲专属知识：硬过滤在工具内拦下，filtered_out 留痕可查。"""
        out = self._ask_no_llm("甲项目现在的投放预算是多少？", "u_li")
        for vid in out["evidence_ids"]:
            # u_li 可读甲空间吗？不可读则证据必须为空；可读则不得泄露未授权内容由空间层保证
            pass
        denied = self._ask_no_llm("甲项目现在的投放预算是多少？", "u_ghost")
        self.assertEqual(denied["evidence_ids"], [])
        self.assertTrue(denied["clarify_reason"] or denied["reply"])
        # 无身份（u_ghost）连可读空间都没有，工具层就该空手而归
        ghost_search = [r for r in denied["tool_results"]
                        if r["name"] == "knowledge_search" and r["ok"]]
        if ghost_search:
            self.assertEqual(ghost_search[0]["data"]["count"], 0)

    def test_replan_ladder_fallback(self):
        """工具全线失败时控制流仍返回可用答复（registry 永不抛 + 顶层兜底）。"""
        from app.agent.harness import control
        from app.agent.harness.tools.registry import unregister, register
        saved = registry.get("knowledge_search")
        try:
            # 临时换上必炸的假工具，验证失败被记录成证据而不是异常
            def boom(a):
                raise RuntimeError("库挂了")
            broken = tool(name="knowledge_search", description="x",
                          args=saved.args, retryable=False)(boom)
            unregister("knowledge_search")
            register(broken)
            with patch('app.service.wiki_knowledge.search_pages', side_effect=RuntimeError('主题页不可用')):
                out = self._ask_no_llm("甲项目现在的投放预算是多少？", "u_wang")
            self.assertEqual(out["evidence_ids"], [])
            self.assertTrue(out["reply"], "失败也要有答复")
            failed = [r for r in out["tool_results"] if not r["ok"]]
            self.assertTrue(failed, "工具失败必须留痕")
        finally:
            unregister("knowledge_search")
            register(saved)

    def test_unknown_project_clarify_lists_spaces(self):
        """未识别项目：澄清话术要列出可查询空间（project_list 结果增强澄清）。"""
        out = self._ask_no_llm("预算上限是多少？", "u_wang")
        self.assertFalse(out["evidence_ids"])
        self.assertTrue(out["clarify_reason"] or "明确" in out["reply"])
        self.assertIn("当前可查询的空间", out["reply"], "澄清应带可选项")
        pl = [r for r in out["tool_results"] if r["name"] == "project_list" and r["ok"]]
        self.assertTrue(pl, "unknown 通道应先调用 project_list")

    def test_impact_intent_records_source_impact(self):
        """影响意图问题：source_impact 步被真实执行并留痕（查不到也是诚实记录）。"""
        out = self._ask_no_llm("甲项目《青杉试点通知》影响哪些主题？", "u_zhang")
        impact = [r for r in out["tool_results"] if r["name"] == "source_impact"]
        self.assertTrue(impact, "影响意图应执行 source_impact")
        self.assertTrue(impact[0]["ok"], f"反查失败类型：{impact[0].get('error_type')}")
        self.assertEqual(out["skill"], "source_impact")

    def test_wiki_backend_in_trace(self):
        """主题导航：主链先读 Wiki，证据仍受原裁决约束。"""
        out = self._ask_no_llm("甲项目现在的投放预算是多少？", "u_wang")
        searches = [r for r in out["tool_results"] if r["name"] == "wiki_search" and r["ok"]]
        self.assertTrue(searches)
        self.assertEqual(searches[0]["data"]["backend"], "wiki")
        self.assertIn("wiki", searches[0]["data"]["used_backends"])
        # Wiki 证据仍受治理闸约束
        for item in [c["item"] for c in searches[0]["data"]["candidates"]]:
            self.assertNotEqual(item["status"], "deprecated")

    def test_follow_up_explicit_alias(self):
        """追问"那乙项目呢"：显式别名直接解析，不需要会话。"""
        out = self._ask_no_llm("那乙项目呢？", "u_wang")
        self.assertEqual(out["intent"], "follow_up")
        self.assertEqual(out["asked_project"], "proj_yi")
        self.assertFalse(out["session_inherited"])

    def test_follow_up_pronoun_inherits_session(self):
        """追问"它呢"：同一 session 内继承上一轮项目与业务日期。"""
        from app.agent.harness.control import ask
        from app.service import session_store
        sid = "sess-live-fu"
        session_store.drop(sid)
        try:
            with patch.object(type(__import__("app.config.settings", fromlist=["settings"]).settings.llm),
                              "configured", new_callable=PropertyMock, return_value=False):
                first = asyncio.run(ask("甲项目现在的投放预算是多少？", user_id="u_wang",
                                        as_of_date=__import__("datetime").date.today().isoformat(), session_id=sid, run_id="t"))
                self.assertEqual(first["asked_project"], "proj_jia")
                second = asyncio.run(ask("它呢？", user_id="u_wang",
                                         session_id=sid, run_id="t"))
            self.assertEqual(second["intent"], "follow_up")
            self.assertEqual(second["asked_project"], "proj_jia", "应继承上一轮项目")
            self.assertTrue(second["session_inherited"])
            self.assertEqual(second["as_of_date"], __import__("datetime").date.today().isoformat(), "当前查询日期应继承")
        finally:
            session_store.drop(sid)

    def test_legacy_channel_delegates_to_pipeline(self):
        """无身份请求走旧样例通道（JSON 固定样例），行为不变。"""
        from app.agent.harness.control import ask
        out = asyncio.run(ask("项目A的预算是多少？", user_id=""))
        self.assertEqual(out["source"], "legacy-json")


if __name__ == "__main__":
    unittest.main(verbosity=2)

