"""意图识别 v2 测试：问题类型、追问指代消解、LLM 兜底边界。"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent.harness.intent import (
    INTENT_FOLLOW_UP,
    INTENT_HISTORY,
    INTENT_RULE,
    INTENT_SOURCE,
    build_alias_registry,
    detect_intent,
    resolve_follow_up,
)


class IntentTypeTests(unittest.TestCase):
    def test_follow_up_forms(self):
        for q in ("那乙呢", "它呢", "乙项目也一样吗", "同样是260万吗", "那公共空间呢？"):
            self.assertEqual(detect_intent(q), INTENT_FOLLOW_UP, q)

    def test_source_and_history_and_rule(self):
        self.assertEqual(detect_intent("《青杉试点通知》影响哪些主题？"), INTENT_SOURCE)
        self.assertEqual(detect_intent("这个来源之前撤回了会受影响吗"), INTENT_SOURCE)
        self.assertEqual(detect_intent("投放预算之前是多少"), INTENT_HISTORY)
        self.assertEqual(detect_intent("甲项目现在的投放预算是多少？"), INTENT_RULE)

    def test_normal(self):
        self.assertEqual(detect_intent("谢谢"), "normal")


class FollowUpResolutionTests(unittest.TestCase):
    REGISTRY = [
        ("proj_jia", "proj_jia"), ("甲项目", "proj_jia"), ("甲", "proj_jia"),
        ("proj_yi", "proj_yi"), ("乙项目", "proj_yi"), ("乙", "proj_yi"),
    ]

    def test_explicit_alias(self):
        proj, inherited = resolve_follow_up("那乙项目呢", self.REGISTRY, None)
        self.assertEqual((proj, inherited), ("proj_yi", False))
        proj, inherited = resolve_follow_up("那乙呢？", self.REGISTRY, None)
        self.assertEqual((proj, inherited), ("proj_yi", False))

    def test_pronoun_inherits_session(self):
        ctx = {"last_project": "proj_jia"}
        proj, inherited = resolve_follow_up("它呢", self.REGISTRY, ctx)
        self.assertEqual((proj, inherited), ("proj_jia", True))
        proj, inherited = resolve_follow_up("那这个呢", self.REGISTRY, ctx)
        self.assertEqual((proj, inherited), ("proj_jia", True))

    def test_unknown_segment_stays_unknown(self):
        proj, inherited = resolve_follow_up("那Q项目呢", self.REGISTRY, None)
        self.assertEqual((proj, inherited), ("", False))

    def test_pronoun_without_session_does_not_inherit(self):
        proj, inherited = resolve_follow_up("它呢", self.REGISTRY, None)
        self.assertEqual((proj, inherited), ("", False))


class AliasRegistryTests(unittest.TestCase):
    """live：MySQL 配置时注册表应包含空间显示名与去后缀短名。"""

    def setUp(self):
        from app.config.settings import settings
        if not settings.mysql.configured:
            self.skipTest("MySQL 未配置")

    def test_registry_contains_space_names(self):
        from app.agent.workflow.triage import _known_projects_mysql
        reg = build_alias_registry(_known_projects_mysql())
        names = [a for a, _ in reg]
        self.assertTrue(any("空间" in n for n in names), f"空间显示名应入注册表：{names}")
        self.assertTrue(any(n in ("甲", "乙") for n in names), f"短名应入注册表：{names}")


class LLmFallbackTests(unittest.TestCase):
    def test_not_configured_returns_unknown(self):
        from app.config import settings as settings_mod
        with patch.object(type(settings_mod.settings.llm), "configured",
                          new_callable=PropertyMock, return_value=False):
            from app.agent.harness.intent import llm_project_fallback
            out = asyncio.run(llm_project_fallback("那Q呢", [("proj_jia", "proj_jia")]))
        self.assertEqual(out, "unknown")

    def test_live_selector_returns_valid_candidate(self):
        """live（花一次 token）：输出必须是候选 id 或 unknown，绝不越界。"""
        from app.config.settings import settings
        if not settings.llm.configured:
            self.skipTest("LLM 未配置")
        from app.agent.harness.intent import llm_project_fallback
        reg = [("甲项目", "proj_jia"), ("乙项目", "proj_yi"), ("甲", "proj_jia"), ("乙", "proj_yi")]
        for q in ("那甲呢", "乙项目现在什么情况"):
            out = asyncio.run(llm_project_fallback(q, reg))
            self.assertIn(out, {"proj_jia", "proj_yi", "unknown"}, f"{q} -> {out}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
