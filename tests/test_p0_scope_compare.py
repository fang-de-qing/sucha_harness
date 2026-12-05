"""P0 范围与比较正确性：先写失败断言（执行文档第五节矩阵）。

契约：
- 多选集合去空去重排序，换序等价；
- 只查用户真正点名且在已选范围内的项目，不能拿第三侧补缺侧；
- 公共空间不得触发跨项目回退；
- 比较按条目自身 project 归属，核对口径/期间/单位；相等答持平；
- 普通与生产 API 契约一致；
- 正常可比与正常缺项答复不被误伤。
"""
import unittest
from unittest.mock import patch

from app.agent.harness.skills import compare, router
from app.agent.harness.control import _compare_verdict, resolve_scope


KNOWN = [("proj_jia", "甲"), ("proj_yi", "乙"),
         ("proj_bing", "丙"), ("proj_ding", "丁")]


class P0ScopeAndCompareTests(unittest.TestCase):

    # --- 范围规范化 -------------------------------------------------------
    def test_scope_normalizes_dedup_and_sort(self):
        spaces = [
            {"space_id": "space_yi", "project_id": "proj_yi"},
            {"space_id": "space_jia", "project_id": "proj_jia"},
            {"space_id": "space_jia", "project_id": "proj_jia"},
        ]
        with patch("app.service.space_service.list_spaces_for_user", return_value=spaces), \
             patch("app.service.space_service.resolve_space",
                   side_effect=lambda space_id: (space_id, space_id.replace("space_", "proj_"))):
            a = resolve_scope("u_wang", ["space_yi", "space_jia", "space_yi"])
            b = resolve_scope("u_wang", ["space_jia", "space_yi", "space_jia"])
        self.assertEqual(a["space_ids"], ["space_jia", "space_yi"])
        self.assertEqual(a["projects"], ["proj_jia", "proj_yi"])
        self.assertEqual(a["space_ids"], b["space_ids"], "换序必须等价")

    # --- 用户指定项目 -----------------------------------------------------
    def test_targets_limited_to_question_and_selected(self):
        targets = compare.parse_targets(
            "甲项目和乙项目谁的投放预算高？",
            scope_projects=["proj_jia", "proj_yi", "proj_bing"], known=KNOWN)
        self.assertEqual(targets, ["proj_jia", "proj_yi"])

    def test_targets_ignore_unselected_project(self):
        targets = compare.parse_targets(
            "甲项目和丁项目谁高？",
            scope_projects=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertNotIn("proj_ding", targets, "未勾选的项目不得被注入")

    def test_targets_fallback_to_selected_without_explicit_names(self):
        targets = compare.parse_targets("这两个项目谁高？",
                                        scope_projects=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertEqual(targets, ["proj_jia", "proj_yi"])

    def test_named_but_unselected_never_falls_back_to_selected(self):
        """① 点名丙丁但只勾甲乙：不能退回比较甲乙。"""
        targets = compare.parse_targets(
            "丙项目和丁项目谁高？",
            scope_projects=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertEqual(targets, [], "点名但未勾选不得替换比较对象")

    def test_partially_named_unselected_is_reported(self):
        """① 点名甲丁但只勾甲乙：只保留甲，并把丁标记为未勾选。"""
        resolution = compare.resolve_targets(
            "甲项目和丁项目谁高？",
            scope_projects=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertEqual(resolution["targets"], ["proj_jia"])
        self.assertEqual(resolution["unselected"], ["proj_ding"])

    # --- 检索只查指定侧 ---------------------------------------------------
    def test_plan_only_queries_requested_sides(self):
        plan = router.compare_plan(
            "甲项目和乙项目谁的投放预算高？", "unknown", "u_wang", "",
            space_ids=["space_jia", "space_yi", "space_bing"],
            projects=["proj_jia", "proj_yi", "proj_bing"], known=KNOWN)
        searched = {s["arguments"].get("project") for s in plan
                    if s["tool"] == "knowledge_search"}
        self.assertEqual(searched, {"proj_jia", "proj_yi"},
                         "勾了丙但只问甲乙，不得检索丙")

    def test_public_only_no_cross_project_fallback(self):
        plan = router.compare_plan(
            "谁高？", "unknown", "u_wang", "",
            space_ids=["space_team_public"], projects=["general"], known=KNOWN)
        cross = [s for s in plan if s["tool"] == "knowledge_search"
                 and s["arguments"].get("cross_project")]
        self.assertEqual(cross, [], "仅公共空间不得走跨项目回退补缺侧")

    # --- 裁决只认指定侧 ---------------------------------------------------
    def test_verdict_ignores_unrequested_third_side(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "甲投放预算180万元", "status": "active"},
            {"id": "b", "project": "proj_bing", "content": "丙投放预算300万元", "status": "active"},
        ]
        result = _compare_verdict(evidence, targets=["proj_jia", "proj_yi"])
        self.assertEqual(result["verdict"], "no_evidence", "丙有证据不能补乙缺侧")

    def test_verdict_accepts_requested_sides_only(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "甲投放预算180万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "乙投放预算250万元", "status": "active"},
            {"id": "c", "project": "proj_bing", "content": "丙投放预算999万元", "status": "active"},
        ]
        result = _compare_verdict(evidence, targets=["proj_jia", "proj_yi"])
        self.assertEqual(result["verdict"], "pass")

    # --- 可比性核对 -------------------------------------------------------
    def test_equal_values_report_tie(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "甲投放预算180万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "乙投放预算180万元", "status": "active"},
        ]
        text = compare.decide("甲和乙谁的投放预算高？", evidence,
                              targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIsNotNone(text)
        self.assertIn("持平", text)
        self.assertNotIn("更高", text)

    def test_current_vs_plan_qualifier_no_rank(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "甲项目当前投放预算为180万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "乙项目方案预算280万元", "status": "active"},
        ]
        text = compare.decide("甲和乙谁的投放预算高？", evidence,
                              targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIsNone(text, "当前口径与方案口径不得排名")

    def test_different_period_no_rank(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "甲项目2025年度投放预算180万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "乙项目2026年度投放预算280万元", "status": "active"},
        ]
        text = compare.decide("甲和乙谁的投放预算高？", evidence,
                              targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIsNone(text, "不同期间不得排名")

    def test_owner_comes_from_project_field_not_alias_guess(self):
        # 正文不含"甲/乙"，也无别名线索；归属只能来自条目自身 project。
        evidence = [
            {"id": "c", "project": "proj_bing", "content": "投放预算300万元", "status": "active"},
            {"id": "d", "project": "proj_ding", "content": "投放预算120万元", "status": "active"},
        ]
        text = compare.decide("丙和丁谁的投放预算高？", evidence,
                              targets=["proj_bing", "proj_ding"], known=KNOWN)
        self.assertIsNotNone(text)
        self.assertIn("丙", text)
        self.assertIn("丁", text)
        self.assertIn("300", text)

    def test_normal_comparison_not_regressed(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "甲投放预算180万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "乙投放预算250万元", "status": "active"},
        ]
        text = compare.decide("甲和乙谁的投放预算高？", evidence,
                              targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIsNotNone(text)
        self.assertIn("250", text)
        self.assertIn(">", text)

    def test_approved_budget_requires_each_side_to_support_approval(self):
        question = "甲和乙谁的投放预算高？按当前已批的投放预算比。"
        targets = ["proj_jia", "proj_yi"]
        evidence = [{"id": "a", "project": targets[0], "content": "当前已批投放预算180万元"},
                    {"id": "b", "project": targets[1], "content": "方案投放预算250万元"}]
        self.assertIsNone(compare.decide(question, evidence, targets, KNOWN))
        self.assertIn("乙", compare.incomparable_detail(question, evidence, targets, KNOWN))
        evidence.append({"id": "c", "project": targets[1], "content": "批复投放预算120万元"})
        result = compare.decide(question, evidence, targets, KNOWN)
        self.assertIn("120", result)
        self.assertNotIn("250", result)

    def test_value_bound_to_asked_metric_not_first_number(self):
        """② 同单位、同口径下，预算必须绑到"预算"后的数值。"""
        evidence = [
            {"id": "a", "project": "proj_jia",
             "content": "当前押金 10 万元，投放预算 300 万元", "status": "active"},
            {"id": "b", "project": "proj_yi",
             "content": "当前押金 20 万元，投放预算 200 万元", "status": "active"},
        ]
        text = compare.decide("甲项目和乙项目谁的投放预算高？", evidence,
                              targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIsNotNone(text)
        self.assertIn("300", text)
        self.assertIn("200", text)
        self.assertIn("甲项目更高", text)
        self.assertNotIn("10万元", text)
        self.assertNotIn("20万元", text)

    def test_value_bound_to_other_metric_when_asked(self):
        """同一材料改问押金，必须取押金数值，不能仍取预算。"""
        evidence = [
            {"id": "a", "project": "proj_jia",
             "content": "当前押金 10 万元，投放预算 300 万元", "status": "active"},
            {"id": "b", "project": "proj_yi",
             "content": "当前押金 20 万元，投放预算 200 万元", "status": "active"},
        ]
        text = compare.decide("甲项目和乙项目谁的押金高？", evidence,
                              targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIsNotNone(text)
        self.assertIn("乙项目更高", text)
        self.assertIn("20", text)
        self.assertNotIn("300", text)

    def test_no_metric_never_ranks(self):
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "押金 10 万元，预算 300 万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "押金 20 万元，预算 200 万元", "status": "active"},
        ]
        self.assertIsNone(compare.decide("甲项目和乙项目谁高？", evidence,
                                         targets=["proj_jia", "proj_yi"], known=KNOWN),
                          "未指定指标不得排名")

    def test_undecided_metric_never_ranks_with_other_metric_value(self):
        """同一小句里预算未定、押金有值，不得拿押金给预算排名。"""
        evidence = [
            {"id": "a", "project": "proj_jia",
             "content": "投放预算未定另收押金30万元", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "投放预算20万元", "status": "active"},
        ]
        question = "甲项目和乙项目谁的投放预算高？"
        self.assertIsNone(compare.decide(question, evidence,
                                         targets=["proj_jia", "proj_yi"], known=KNOWN))
        detail = compare.incomparable_detail(question, evidence,
                                             targets=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertIn("未定", detail)
        self.assertIn("预算", detail)
        self.assertNotIn("押金30", detail, "不得把押金金额说成预算")

    def test_different_quarters_lists_period_and_amount(self):
        """同年不同季度不是同期间；澄清要回显期间与金额。"""
        evidence = [
            {"id": "a", "project": "proj_jia",
             "content": "2025年一季度投放预算30万元", "status": "active"},
            {"id": "b", "project": "proj_yi",
             "content": "2025年四季度投放预算20万元", "status": "active"},
        ]
        question = "甲项目和乙项目谁的投放预算高？"
        self.assertIsNone(compare.decide(question, evidence,
                                         targets=["proj_jia", "proj_yi"], known=KNOWN),
                          "不同季度不得充当同期间")
        detail = compare.incomparable_detail(question, evidence,
                                             targets=["proj_jia", "proj_yi"], known=KNOWN)
        for token in ("甲项目", "2025年一季度", "30万元", "乙项目", "2025年四季度", "20万元", "同一季度"):
            self.assertIn(token, detail)

    def test_verify_step_uses_specific_incomparable_reason(self):
        """裁决层必须把上述具体原因透出，不能只给笼统口径提示。"""
        from app.agent.harness.control import verify_step
        cases = [
            ([{"id": "a", "project": "proj_jia", "content": "投放预算未定另收押金30万元", "status": "active"},
              {"id": "b", "project": "proj_yi", "content": "投放预算20万元", "status": "active"}], "未定"),
            ([{"id": "a", "project": "proj_jia", "content": "2025年一季度投放预算30万元", "status": "active"},
              {"id": "b", "project": "proj_yi", "content": "2025年四季度投放预算20万元", "status": "active"}], "2025年一季度"),
        ]
        with patch("app.agent.harness.control._aggregate", side_effect=lambda records: (evidence, [])), \
             patch("app.agent.harness.scope.scoped", return_value=None):
            for evidence, token in cases:
                state = dict(question="甲项目和乙项目谁的投放预算高？", tool_results=[],
                             _compare_mode=True, scope_projects=["proj_jia", "proj_yi"],
                             scenario="normal", asked_project="proj_jia")
                verify_step(state)
                self.assertEqual(state["verdict"], "no_evidence")
                self.assertIn(token, state["clarify_reason"])

    # --- 裁决层把不可比转成澄清，不让成文自由比 -------------------------
    def test_available_but_incomparable_goes_clarify(self):
        import asyncio
        from app.agent.harness.control import ask
        ans = asyncio.run(ask("甲项目和乙项目谁的投放预算高？", user_id="u_wang",
                              run_id="p0-integration", space_ids=["space_jia", "space_yi"]))
        self.assertEqual(ans.get("verdict"), "no_evidence",
                         "两侧齐备但口径未对齐不得放行成文")
        self.assertEqual(ans.get("compare_targets"), ["proj_jia", "proj_yi"])
        self.assertNotIn("更高", ans.get("reply", ""), "不得让 LLM 自由排出高低")

    def test_fact_question_not_affected(self):
        import asyncio
        from app.agent.harness.control import ask
        ans = asyncio.run(ask("甲项目的投放预算是多少？", user_id="u_wang",
                              run_id="p0-fact", space_ids=["space_jia"]))
        self.assertEqual(ans.get("verdict"), "pass")
        self.assertIn("180", ans.get("reply", ""))

    def test_unselected_named_projects_go_clarify(self):
        """① 端到端：问丙丁但只勾甲乙，不得拿甲乙数值作答。"""
        import asyncio
        from app.agent.harness.control import ask
        ans = asyncio.run(ask("丙项目和丁项目谁高？", user_id="u_wang",
                              run_id="p0-unselected", space_ids=["space_jia", "space_yi"]))
        self.assertEqual(ans.get("verdict"), "no_evidence")
        self.assertEqual(ans.get("compare_targets"), [])
        self.assertIn("丙", ans.get("reply", ""))
        self.assertTrue(any(k in ans.get("reply", "") for k in ("勾选", "扩选")),
                        "应提示扩选，不得拿已选甲乙作答")
        self.assertNotIn("180", ans.get("reply", ""))

    def test_control_session_key_uses_full_scope(self):
        """问答续办键必须按完整多选集合构造，单空间保持旧键。"""
        import asyncio
        from unittest.mock import patch
        from app.agent.harness.control import run_harness
        from app.service import session_store

        class _Stop(BaseException):
            pass

        captured = []

        def _spy(key, new=None):
            captured.append(key)
            raise _Stop()

        wanted = session_store.scope_key(
            "qa", "u_wang", ["space_jia", "space_yi"], "scope-key-case")
        # G2 后首次读待办走 peek_prompt（只读），按意图才 exchange 消费；
        # 范围键在 peek 时确定，因此 spy peek_prompt 验证完整空间集合键。
        with patch("app.service.session_store.peek_prompt", side_effect=_spy):
            with self.assertRaises(_Stop):
                asyncio.run(run_harness(
                    "p0-scope-key", "甲项目的投放预算是多少？", user_id="u_wang",
                    session_id="scope-key-case", space_ids=["space_jia", "space_yi"],
                    scope_projects=["proj_jia", "proj_yi"]))
        self.assertTrue(captured)
        self.assertEqual(captured[0], wanted)

    # --- 并列事实查询（C-02 回归）-----------------------------------------
    def test_parallel_fact_query_is_not_a_ranking(self):
        """'分别是什么/各是多少'是并列取数，不是高低排名。"""
        self.assertTrue(router._is_compare("甲和乙的结算周期分别是什么？"),
                        "并列查询仍走 compare 技能取两侧事实（设计意图）")
        self.assertFalse(compare.is_ranking("甲和乙的结算周期分别是什么？"))
        self.assertTrue(compare.is_ranking("甲项目和乙项目谁的投放预算高？"))
        self.assertTrue(compare.is_ranking("甲和乙哪个押金更高？"))

    def test_parallel_query_plan_no_require_value(self):
        """并列查询不能启用 require_value，否则文本枚举值（季结/月结）被清空。"""
        plan = router.compare_plan(
            "甲和乙的结算周期分别是什么？", "proj_jia", "u_both", "2026-12-05",
            space_ids=["space_jia", "space_yi"],
            projects=["proj_jia", "proj_yi"], known=KNOWN)
        self.assertEqual(len(plan), 2)
        self.assertTrue(all(not s["arguments"].get("require_value") for s in plan),
                        "并列查询不应启用数值过滤")

    def test_parallel_query_decide_returns_none(self):
        """并列查询没有大小结论可注入；decide 必须返回 None，交给 LLM 列两侧事实。"""
        evidence = [
            {"id": "a", "project": "proj_jia", "content": "结算周期为季结", "status": "active"},
            {"id": "b", "project": "proj_yi", "content": "结算周期为月结", "status": "active"},
        ]
        self.assertIsNone(compare.decide("甲和乙的结算周期分别是什么？", evidence,
                                         targets=["proj_jia", "proj_yi"], known=KNOWN))

    # --- 两套 API 契约一致 -----------------------------------------------
    def test_production_contract_exposes_space_ids(self):
        from pathlib import Path
        from app.controller import production
        src = Path(production.__file__).read_text(encoding="utf-8")
        self.assertIn("'space_ids'", src, "生产 API 白名单须含 space_ids")
        self.assertIn("'compare_targets'", src, "生产 API 白名单须含 compare_targets")
        self.assertIn("'compare_unselected'", src, "生产 API 白名单须含 compare_unselected")


if __name__ == "__main__":
    unittest.main()
