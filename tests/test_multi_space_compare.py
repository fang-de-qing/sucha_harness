"""多选项目空间 + 比较题两侧核对：先写失败断言，锁定四条契约。

-user_wang 真实可读甲/乙/丙/公共；甲侧高分不能挤掉乙侧候选。
- 比较裁决必须两侧都有证据，缺一侧不得判 pass。
- 草稿正文出现"无法比较/未提供"却标回答 → 拒绝。
- 多选里掺入无权限空间 → 403，不静默丢弃。
"""
import asyncio
import unittest
from unittest.mock import patch

from app.agent.harness.skills import compare, router
from app.agent.workflow.answer import validate_draft


class MultiSpaceCompareTests(unittest.TestCase):

    # --- 契约 1：分组检索，两侧都进候选 -----------------------------------
    def test_compare_plan_groups_by_project(self):
        """比较计划必须按项目分组各取 top_k，不能一次整串全局截断。"""
        plan = router.compare_plan(
            "甲项目和乙项目谁的投放预算高？", "unknown", "u_wang", "",
            space_ids=["space_jia", "space_yi"], projects=["proj_jia", "proj_yi"])
        searches = [s for s in plan if s["tool"] == "knowledge_search"]
        self.assertGreaterEqual(len(searches), 2,
                                "应每个项目各发一次检索")
        projs = {s["arguments"].get("project") for s in searches}
        self.assertTrue({"proj_jia", "proj_yi"} <= projs,
                        f"两侧项目都要检索，实际={projs}")

    def test_real_candidates_contain_both_sides(self):
        """真实数据：u_wang 问甲乙预算，候选须同时含两侧 project。"""
        from app.service.knowledge_db import load_retrievable_items
        from app.capability.retriever import hard_filter
        items = load_retrievable_items("u_wang", "")
        kept, _ = hard_filter(items, "proj_jia", allow_cross_project=True)
        plan = router.compare_plan(
            "甲项目和乙项目谁的投放预算高？", "unknown", "u_wang", "",
            space_ids=["space_jia", "space_yi"], projects=["proj_jia", "proj_yi"])
        cands = []
        for step in plan:
            if step["tool"] != "knowledge_search":
                continue
            p = step["arguments"].get("project", "")
            side = [i for i in kept if i["project"] == p]
            from app.capability.retriever import keyword_search
            cands += keyword_search(side, "投放预算", step["arguments"].get("top_k"))
        projects = {c["item"]["project"] for c in cands}
        self.assertIn("proj_jia", projects)
        self.assertIn("proj_yi", projects)

    # --- 契约 2：比较裁决两侧校验 -----------------------------------------
    def test_verify_rejects_single_side(self):
        """只有甲侧证据时，比较分支不得判 pass。"""
        from app.agent.harness.control import _compare_verdict
        only_jia = [{"id": "V-37f0c97f", "project": "proj_jia",
                     "content": "甲项目当前投放预算为 180 万元", "status": "active"}]
        result = _compare_verdict(only_jia)
        self.assertEqual(result["verdict"], "no_evidence")
        self.assertFalse(result["sufficient"])
        self.assertNotIn("两侧均有", result["reason"])

    def test_verify_accepts_both_sides(self):
        from app.agent.harness.control import _compare_verdict
        both = [
            {"id": "a", "project": "proj_jia", "content": "甲项目投放预算 180 万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "乙项目投放预算 250 万元", "status": "active"},
        ]
        result = _compare_verdict(both)
        self.assertEqual(result["verdict"], "pass")
        self.assertTrue(result["sufficient"])

    # --- 契约 3：草稿自相矛盾拦截 -----------------------------------------
    def test_draft_self_contradiction_rejected(self):
        ev = [{"id": "V-14fbfcc2", "content": "甲项目方案预算 280 万元"}]
        draft = ('{"类型":"回答","answered":true,"证据ID":["V-14fbfcc2"],'
                 '"正文":"甲项目投放预算为280万元，乙项目未提供预算信息，因此无法比较。"}')
        with self.assertRaises(ValueError):
            validate_draft(draft, ev)

    def test_normal_comparison_draft_accepted(self):
        ev = [{"id": "a", "content": "甲项目投放预算 180 万元"},
              {"id": "b", "content": "乙项目投放预算 250 万元"}]
        draft = ('{"类型":"回答","answered":true,"证据ID":["a","b"],'
                 '"正文":"按生效数据规则比较：乙项目 250万元 > 甲项目 180万元，乙项目更高。"}')
        out = validate_draft(draft, ev)
        self.assertTrue(out["reply"].startswith("按生效数据规则比较"))

    # --- 契约 4：多选权限核对 ---------------------------------------------
    def test_multi_space_unauthorized_403(self):
        from app.agent.harness.control import ask
        from app.service.member_service import ApiError
        readable = [{"space_id": "space_jia", "project_id": "proj_jia"}]
        with patch("app.service.space_service.list_spaces_for_user", return_value=readable):
            with self.assertRaises(ApiError) as caught:
                asyncio.run(ask("甲乙谁预算高", user_id="u_wang",
                                space_ids=["space_jia", "space_yi"]))
            self.assertEqual(caught.exception.status, 403)

    def test_multi_space_resolves_projects(self):
        """多选空间解析成项目集合，供 compare_plan 分组使用。"""
        from app.agent.harness.control import resolve_scope
        spaces = [
            {"space_id": "space_jia", "project_id": "proj_jia"},
            {"space_id": "space_yi", "project_id": "proj_yi"},
        ]
        with patch("app.service.space_service.list_spaces_for_user", return_value=spaces), \
             patch("app.service.space_service.resolve_space",
                   side_effect=lambda space_id: (space_id, space_id.replace("space_", "proj_"))):
            result = resolve_scope("u_wang", ["space_jia", "space_yi"])
            self.assertEqual(result["space_ids"], ["space_jia", "space_yi"])
            self.assertEqual(set(result["projects"]), {"proj_jia", "proj_yi"})


if __name__ == "__main__":
    unittest.main()
