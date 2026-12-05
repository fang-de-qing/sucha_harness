"""在线多轮问答修复：A/B/C 三个现场阻断的失败先行断言。

交付单位是用户从页面发起的一整段对话，不是单个规划函数：
- A 补槽："甲乙谁的投放预算高？"→"按当前已批的投放预算比。"
  必须继承原 compare 任务与甲乙两侧，不能退化成 fact_answer 只答甲。
- B 改问乙：紧接 A 问"那乙项目当前有多少？"
  目标收窄为乙、继承投放预算；允许说明缺乙，禁止退回答甲。
- C 指代归属："甲项目的当前投放预算是多少？"→"这笔钱是哪个项目的？"
  必须绑定上轮实际采用的事实条目与项目元数据，不能拿同金额的通用资料替代。
"""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from app.agent.harness import planning
from app.service import session_store

SPACES = ["space_jia", "space_yi"]
PROJECTS = ["proj_jia", "proj_yi"]
ALIASES = [("甲", "proj_jia"), ("乙", "proj_yi"),
           ("甲项目", "proj_jia"), ("乙项目", "proj_yi")]


def _ctx_a(**over):
    base = dict(
        original_task="甲项目和乙项目谁的投放预算高？",
        original_skill="compare",
        target_projects=list(PROJECTS),
        target_space_ids=list(SPACES),
        metric="投放预算", topic="投放预算", period="", caliber="",
        answered=[], missing=["口径"], step="await_caliber",
        fact_ownership=[], pending_id="p-1",
        candidates=[], recent_questions=["甲项目和乙项目谁的投放预算高？"],
        last_project="", aliases=list(ALIASES), checkpoint_version=1,
    )
    base.update(over)
    return base


class TurnResolution(unittest.TestCase):
    def setUp(self):
        self._kp = patch("app.agent.harness.skills.compare.known_projects", return_value=[])
        self._kp.start()

    def tearDown(self):
        self._kp.stop()

    def test_A_补槽继承比较双方与技能(self):
        plan = planning.resolve_turn(
            "按当前已批的投放预算比。", context=_ctx_a(),
            visible_spaces=SPACES, skills=["fact_answer", "compare", "source_trace"])
        self.assertEqual(plan.turn_type, "slot_fill")
        self.assertEqual(plan.skill_id, "compare", "补槽不是新问题，不得退化成事实问答")
        self.assertEqual(plan.target_projects, PROJECTS, "甲乙两侧必须一起继承")
        self.assertEqual(set(plan.target_space_ids), set(SPACES))
        self.assertIn("甲", plan.resolved_question)
        self.assertIn("乙", plan.resolved_question)
        self.assertIn("投放预算", plan.resolved_question)
        self.assertIn("已批", plan.resolved_question)
        self.assertEqual(plan.missing_fields, [], "口径已补，不再缺口径")

    def test_B_显式对象收窄为乙并继承指标(self):
        plan = planning.resolve_turn(
            "那乙项目当前有多少？", context=_ctx_a(caliber="已批"),
            visible_spaces=SPACES, skills=["fact_answer", "compare", "source_trace"])
        self.assertEqual(plan.turn_type, "follow_up")
        self.assertEqual(plan.target_projects, ["proj_yi"], "目标必须收窄为乙")
        self.assertEqual(plan.target_space_ids, ["space_yi"], "只查获准的乙空间")
        self.assertEqual(plan.skill_id, "fact_answer")
        self.assertIn("投放预算", plan.resolved_question, "追问继承上轮指标")
        self.assertNotIn("甲项目", plan.resolved_question, "不得把甲写回还原问题")

    def test_C_指代绑定上轮事实与项目(self):
        ctx = _ctx_a(
            original_task="甲项目的当前投放预算是多少？", original_skill="fact_answer",
            target_projects=["proj_jia"], target_space_ids=["space_jia"],
            step="answered", missing=[],
            fact_ownership=[dict(id="V-37f0c97f", project="proj_jia",
                                 space="space_jia", metric="投放预算", caliber="当前")])
        plan = planning.resolve_turn(
            "这笔钱是哪个项目的？", context=ctx,
            visible_spaces=["space_jia"], skills=["fact_answer", "compare", "source_trace"])
        self.assertEqual(plan.turn_type, "follow_up")
        self.assertEqual(plan.focus_intent, "ownership")
        self.assertEqual(plan.focus_refs, ["V-37f0c97f"], "必须绑定上轮实际采用的证据")
        self.assertEqual(plan.target_projects, ["proj_jia"])
        self.assertEqual(plan.target_space_ids, ["space_jia"])
        self.assertIn("V-37f0c97f", plan.resolved_question)

    def test_D_纠正匹配现有候选且不作废旧焦点之外内容(self):
        ctx = _ctx_a(
            original_task="甲项目8月29日的会议讲了什么？", original_skill="source_trace",
            step="await_selection", missing=["会议场次"],
            candidates=[dict(id="SRC-BUDGET", label="预算评审会"),
                        dict(id="SRC-REBATE", label="返点讨论会")])
        plan = planning.resolve_turn(
            "不是预算会，是返点那场", context=ctx,
            visible_spaces=SPACES, skills=["fact_answer", "compare", "source_trace"])
        self.assertEqual(plan.turn_type, "correction")
        self.assertEqual(plan.focus_refs, ["SRC-REBATE"])
        self.assertEqual(plan.skill_id, "source_trace")

    def test_明确换题不继承旧任务(self):
        plan = planning.resolve_turn(
            "返点怎么算？", context=_ctx_a(),
            visible_spaces=SPACES, skills=["fact_answer", "compare", "source_trace"])
        self.assertEqual(plan.turn_type, "topic_switch")
        self.assertEqual(plan.target_projects, [], "换题不得沿用旧比较对象")

    def test_空目标不猜首空间(self):
        ctx = _ctx_a(target_space_ids=[], target_projects=[])
        plan = planning.resolve_turn(
            "按当前已批的投放预算比。", context=ctx,
            visible_spaces=SPACES, skills=["fact_answer", "compare"])
        self.assertTrue(plan.target_space_ids, "空目标不得猜首空间")
        self.assertEqual(set(plan.target_space_ids), set(SPACES))


class CheckpointAtEveryExit(unittest.TestCase):
    def setUp(self):
        self.key = session_store.scope_key("qa", "u_wang", SPACES, "sess-multiturn")

    def tearDown(self):
        session_store.drop(self.key)

    def test_检查点带版本与有界历史(self):
        from app.agent.harness.control import write_checkpoint
        for i in range(12):
            ok = write_checkpoint(
                self.key, dict(original_task=f"q{i}", original_skill="compare",
                               target_projects=PROJECTS, target_space_ids=SPACES,
                               metric="投放预算", fact_ownership=[],
                               answered=[], missing=[], step="await_caliber",
                               candidates=[], pending_id="", checkpoint_version=i))
            self.assertTrue(ok)
        cp = session_store.get_checkpoint(self.key)
        self.assertEqual(cp["version"], 12)
        self.assertLessEqual(len(cp.get("history", [])), 10)

    def test_迟到响应不覆盖新焦点(self):
        from app.agent.harness.control import write_checkpoint
        write_checkpoint(self.key, dict(original_task="新焦点", checkpoint_version=3))
        result = write_checkpoint(
            self.key, dict(original_task="迟到旧焦点", checkpoint_version=2),
            expected_version=2)
        self.assertFalse(result, "版本落后于检查点的响应必须被丢弃")
        self.assertEqual(session_store.get_checkpoint(self.key)["original_task"], "新焦点")

    def test_澄清出口也写检查点(self):
        from app.agent.harness.control import checkpoint_from_state
        cp = checkpoint_from_state(dict(
            question="按当前已批的投放预算比。", raw_question="按当前已批的投放预算比。",
            skill="compare", asked_project="unknown", space_id="space_jia",
            space_ids=SPACES, compare_targets=PROJECTS, evidence=[],
            verdict="no_evidence", sufficient=False, backend="clarify:compare",
            turn_context=_ctx_a(), turn_plan=None))
        self.assertEqual(cp["original_task"], "甲项目和乙项目谁的投放预算高？")
        self.assertEqual(cp["original_skill"], "compare")
        self.assertEqual(cp["step"], "await_caliber")


class LiveMetricInheritance(unittest.TestCase):
    """现场复现：检查点 metric 为空（compare 澄清出口未写指标），
    原任务含"投放预算"。旧实现把"那乙项目当前有多少？"还原成无指标的问句，
    检索召回了事项数量/负责人而非预算金额。"""

    def _live_ctx(self, **over):
        ctx = _ctx_a(metric="", caliber="已批", step="await_caliber")
        ctx.update(over)
        return ctx

    def _resolve(self, question, ctx):
        # 规则层断言：别名用 ctx 自带的，patch 掉会查库的 known_projects，
        # 避免 MySQL 临时不可用时把纯规则测试卡死。
        with patch("app.agent.harness.skills.compare.known_projects", return_value=[]):
            return planning.resolve_turn(
                question, context=ctx, visible_spaces=SPACES,
                skills=["fact_answer", "compare", "source_trace"])

    def test_显式对象收窄在现场态仍继承指标(self):
        plan = self._resolve("那乙项目当前有多少？", self._live_ctx())
        self.assertEqual(plan.target_projects, ["proj_yi"])
        self.assertIn("投放预算", plan.resolved_question,
                      "现场 metric 为空时也必须从原任务继承指标")
        self.assertNotIn("有1项", plan.resolved_question)

    def test_检查点澄清出口写入指标(self):
        from app.agent.harness.control import checkpoint_from_state
        state = dict(
            question="按当前已批的投放预算比。",
            resolved_question="甲项目和乙项目谁的投放预算高？按当前已批的投放预算比。",
            raw_question="按当前已批的投放预算比。",
            skill="compare", asked_project="unknown", space_id="space_jia",
            space_ids=SPACES, compare_targets=PROJECTS, evidence=[],
            verdict="no_evidence", sufficient=False, backend="clarify:compare",
            turn_context=_ctx_a(metric=""), turn_plan=None)
        cp = checkpoint_from_state(state)
        self.assertEqual(cp["metric"], "投放预算",
                         "compare 澄清出口也要把指标写进检查点，供下一轮继承")

    def test_当前与已批口径差异只问差异(self):
        plan = self._resolve("那乙项目当前有多少？", self._live_ctx())
        # 指标必须回到还原问题；口径差异不吞掉指标，最多在 missing 体现。
        self.assertIn("投放预算", plan.resolved_question)
        self.assertTrue(plan.metric)


class PlannerGuard(unittest.TestCase):
    def setUp(self):
        self._kp = patch("app.agent.harness.skills.compare.known_projects", return_value=[])
        self._kp.start()

    def tearDown(self):
        self._kp.stop()

    def test_llm_模型输出无法放宽目标空间(self):
        ctx = _ctx_a()
        plan = planning.resolve_turn(
            "那乙项目当前有多少？", context=ctx,
            visible_spaces=SPACES, skills=["fact_answer", "compare"])
        self.assertTrue(set(plan.target_space_ids) <= set(ctx["visible_spaces"]) if ctx.get("visible_spaces")
                        else set(plan.target_space_ids) <= set(SPACES))

    def test_模型超时回退确定性规则(self):
        def boom(system, payload):
            raise TimeoutError()
        with patch("app.agent.harness.planning._llm_plan", side_effect=boom):
            plan = resolve_turn_with_llm_probe()
        self.assertEqual(plan.plan_source, "fallback")
        self.assertEqual(plan.skill_id, "compare")

    def test_归属还原问题不被模型改回原话(self):
        """现场 LLM 会把"该事项（依据：V-37f0c97f）属于哪个项目？"改回原话。
        guard 必须守住归属锚点：模型只能改语言表述，不能抹掉证据定位符。"""
        ctx = _ctx_a(fact_ownership=[dict(id="V-37f0c97f", project="proj_jia",
                                          space="space_jia", metric="投放预算")])
        base = planning.resolve_turn("这笔钱是哪个项目的？", context=ctx,
                                     visible_spaces=["space_jia"],
                                     skills=["fact_answer"])
        self.assertEqual(base.focus_intent, "ownership")
        self.assertIn("V-37f0c97f", base.resolved_question)
        # 模拟模型把还原问题改回原话：guard 后仍应保留锚点。
        from app.agent.harness.planning import TurnPlan
        candidate = base.model_copy(deep=True)
        candidate.resolved_question = "这笔钱是哪个项目的？"
        guarded = planning._guard(base, candidate, ctx, ["space_jia"])
        self.assertIn("V-37f0c97f", guarded.resolved_question,
                      "归属证据定位符不能被模型润色抹掉")


class OwnershipEvidence(unittest.TestCase):
    def test_归属追问回读上轮绑定证据(self):
        """当轮检索没召回上轮证据时，归属追问必须按 ID 回读，不能判 no_evidence。"""
        from app.agent.harness.control import _rehydrate_ownership
        state = dict(ownership_refs=["V-37f0c97f"], user_id="u_wang",
                     space_ids=["space_jia"], ownership_project="proj_jia")
        evidence = []  # 当轮检索空
        fake = [dict(id="V-37f0c97f", project="proj_jia", space_id="space_jia")]
        with patch("app.service.knowledge_db.load_retrievable_items", return_value=fake):
            out = _rehydrate_ownership(state, evidence)
        self.assertTrue(any(e.get("id") == "V-37f0c97f" for e in out),
                        "归属追问应回读上轮绑定的证据条目")


def resolve_turn_with_llm_probe():
    def boom(system, payload):
        raise TimeoutError()
    with patch("app.agent.harness.planning._llm_plan", side_effect=boom):
        return planning.resolve_turn(
            "按当前已批的投放预算比。", context=_ctx_a(),
            visible_spaces=SPACES, skills=["fact_answer", "compare"],
            use_llm=True)


if __name__ == "__main__":
    unittest.main()


class LiveAcceptanceAssertions(unittest.TestCase):
    """现场验收断言本身也要被测：的事项数量答复必须判失败。"""

    def setUp(self):
        from tests.accept_live_multiturn_qa import _check_q1
        self.check = _check_q1

    def test_现场旧记录被判失败(self):
        with open(Path(__file__).parent.parent /
                  "runs/live-multiturn-review-current.json", encoding="utf8") as fh:
            d = json.load(fh)
        q1 = d["Q1"]["逐轮"]
        turns = [
            dict(reply=t["答复"], resolved_question=t["还原"],
                 evidence_ids=t["证据"], compare_targets=[], skill=t["技能"])
            for t in q1
        ]
        turns[1]["compare_targets"] = ["proj_jia", "proj_yi"]
        checks = self.check(turns)
        self.assertFalse(checks["三轮答乙预算或明确缺依据"],
                         "答事项数量/负责人/编号必须判失败")
        self.assertFalse(checks["三轮还原保留投放预算"],
                         "还原丢指标必须判失败")

    def test_金额答复判通过(self):
        turns = [
            dict(reply="需要澄清，请明确口径。", resolved_question="甲乙谁的投放预算高？",
                 evidence_ids=[], compare_targets=[], skill="compare"),
            dict(reply="需要澄清，请明确口径。",
                 resolved_question="甲乙谁的投放预算高？按已批比。",
                 evidence_ids=[], compare_targets=["proj_jia", "proj_yi"], skill="compare"),
            dict(reply="乙项目当前投放预算为250万元。[V-2304b415]",
                 resolved_question="乙项目当前的投放预算是多少？",
                 evidence=[dict(id="V-2304b415", project="proj_yi", status="active",
                                content="乙项目当前投放预算为250万元。")],
                 evidence_ids=["V-2304b415"], compare_targets=[], skill="fact_answer"),
        ]
        checks = self.check(turns)
        self.assertTrue(checks["三轮答乙预算或明确缺依据"])
        self.assertTrue(checks["三轮还原保留投放预算"])
        self.assertFalse(checks["次轮按已补口径推进"])
        turns[2]["evidence"][0]["content"] = "乙项目当前投放预算为125万元。"
        self.assertFalse(self.check(turns)["三轮答乙预算或明确缺依据"])
        turns[2]["evidence"] = []
        self.assertFalse(self.check(turns)["三轮答乙预算或明确缺依据"])

    def test_明确缺乙预算判通过(self):
        turns = [
            dict(reply="需要澄清", resolved_question="甲乙谁的投放预算高？",
                 evidence_ids=[], compare_targets=[], skill="compare"),
            dict(reply="需要澄清", resolved_question="甲乙谁的投放预算高？按已批比。",
                 evidence_ids=[], compare_targets=["proj_jia", "proj_yi"], skill="compare"),
            dict(reply="当前生效知识库中没有乙项目已批投放预算的依据，无法给出金额。",
                 resolved_question="乙项目当前的投放预算是多少？",
                 evidence_ids=[], compare_targets=[], skill="fact_answer"),
        ]
        checks = self.check(turns)
        self.assertTrue(checks["三轮答乙预算或明确缺依据"])


class AmountEvidenceGate(unittest.TestCase):
    """问预算金额时，证据只写"决定/执行人/编号"没有金额 → 不能成文，
    必须澄清缺哪种预算金额。"""

    def test_无金额数值不得成文为执行人编号(self):
        from app.agent.harness.control import _amount_gate
        state = dict(question="乙项目当前的投放预算是多少？",
                     asked_project="proj_yi", caliber="已批")
        evidence = [dict(id="V-32488843", project="proj_yi", topic="投放预算",
                         content="决定：同意，由周九执行，编号 seed1000-0030-0。")]
        out = _amount_gate(state, evidence)
        self.assertFalse(out["sufficient"], "无金额依据不得判 pass")
        self.assertIn("乙", out["clarify_reason"])
        self.assertIn("预算", out["clarify_reason"])

    def test_有金额数值放行(self):
        from app.agent.harness.control import _amount_gate
        state = dict(question="乙项目当前的投放预算是多少？", asked_project="proj_yi")
        evidence = [dict(id="V-YI-250", project="proj_yi", topic="投放预算",
                         content="乙项目当前投放预算为250万元。")]
        out = _amount_gate(state, evidence)
        self.assertTrue(out["sufficient"])
