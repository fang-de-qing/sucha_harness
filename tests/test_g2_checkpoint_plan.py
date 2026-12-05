"""G2 主控与上下文检查点：失败先行断言。

契约（执行文档 G2 / 第三节）：
- 结构化规划输出（TurnPlan 严格模型）与逐轮检查点，按身份 + 完整空间键隔离；
- 插话不吞待办：只有续办/取消/明确换题才消费待办，普通追问保留；
- 纠正后不复用旧证据：检查点记录待核实维度，换题/纠正时清掉旧焦点；
- 模型故障降级：规划失败回退确定性路由，仍产出合法 TurnPlan；
- 三轮闭环：那乙呢 / 不是这场 / 这事谁跟，焦点随轮推进而非固定句式。
"""
import unittest
from unittest.mock import patch

from app.service import session_store


class G2PromptIntent(unittest.TestCase):
    """插话不吞待办的核心决策：纯函数，便于无环境单测。"""

    def test_选项序号是续办(self):
        from app.agent.harness.control import prompt_intent
        p = dict(question="8月29日开了什么会？", options=["预算会", "返点会"], run_id="r")
        self.assertEqual(prompt_intent("第二个", p), "resume")
        self.assertEqual(prompt_intent("返点会", p), "resume")

    def test_明确取消是取消(self):
        from app.agent.harness.control import prompt_intent
        p = dict(question="8月29日开了什么会？", options=["预算会", "返点会"], run_id="r")
        self.assertEqual(prompt_intent("取消", p), "cancel")
        self.assertEqual(prompt_intent("暂不选择，返回聊天", p), "cancel")

    def test_插话保留待办(self):
        from app.agent.harness.control import prompt_intent
        p = dict(question="8月29日开了什么会？", options=["预算会", "返点会"], run_id="r")
        self.assertEqual(prompt_intent("那乙呢", p), "keep")
        self.assertEqual(prompt_intent("甲项目的预算是多少", p), "keep")

    def test_来源选项按SRC识别(self):
        from app.agent.harness.control import prompt_intent
        p = dict(question="开了什么会？", options=["SRC-001", "SRC-002"], run_id="r")
        self.assertEqual(prompt_intent("第二个", p), "resume")
        self.assertEqual(prompt_intent("SRC-002", p), "resume")


class G2Checkpoint(unittest.TestCase):
    def setUp(self):
        self.key = session_store.scope_key(
            "qa", "u_wang", ["space_jia", "space_yi"], "sess-g2")

    def tearDown(self):
        session_store.drop(self.key)

    def test_检查点按完整空间键隔离(self):
        key_ab = session_store.scope_key("qa", "u_wang", ["space_jia", "space_yi"], "s")
        key_ac = session_store.scope_key("qa", "u_wang", ["space_jia", "space_bing"], "s")
        self.assertNotEqual(key_ab, key_ac)
        session_store.save_checkpoint(key_ab, dict(turn=1, focus="proj_jia"))
        session_store.save_checkpoint(key_ac, dict(turn=2, focus="proj_bing"))
        self.assertEqual(session_store.get_checkpoint(key_ab)["focus"], "proj_jia")
        self.assertEqual(session_store.get_checkpoint(key_ac)["focus"], "proj_bing")

    def test_检查点记录结构化字段(self):
        session_store.save_checkpoint(self.key, dict(
            turn_type="follow_up", target_space_ids=["space_jia", "space_yi"],
            resolved_question="甲乙预算谁高", focus_refs=["KB-JIA-1"],
            skill_id="compare", missing_fields=["口径"], step="await_scope"))
        cp = session_store.get_checkpoint(self.key)
        self.assertEqual(cp["turn_type"], "follow_up")
        self.assertEqual(cp["skill_id"], "compare")
        self.assertEqual(cp["missing_fields"], ["口径"])
        self.assertEqual(cp["step"], "await_scope")

    def test_换题清掉旧焦点但保留待办(self):
        session_store.save_checkpoint(self.key, dict(turn=1, focus_refs=["KB-JIA-1"]))
        session_store.exchange_prompt(self.key, dict(question="开了什么会？", options=["a", "b"]))
        session_store.apply_turn(self.key, turn_type="topic_switch", focus_refs=[])
        cp = session_store.get_checkpoint(self.key)
        self.assertEqual(cp.get("focus_refs", []), [])
        # 明确换题不清待办（待办只在用户主动取消/确认时消费）
        self.assertIsNotNone(session_store.peek_prompt(self.key))


class G2Planner(unittest.TestCase):
    def test_规划输出严格模型(self):
        from app.agent.harness.planning import TurnPlan
        p = TurnPlan.model_validate(dict(
            turn_type="follow_up", target_space_ids=["space_jia", "space_yi"],
            resolved_question="甲乙预算谁高", focus_refs=[], skill_id="compare",
            missing_fields=["口径"]))
        self.assertEqual(p.turn_type, "follow_up")
        self.assertEqual(p.skill_id, "compare")

    def test_非法turn_type被拒(self):
        from pydantic import ValidationError
        from app.agent.harness.planning import TurnPlan
        with self.assertRaises(ValidationError):
            TurnPlan.model_validate(dict(
                turn_type="瞎写的类型", target_space_ids=["space_jia"],
                resolved_question="?", focus_refs=[], skill_id="fact_answer",
                missing_fields=[]))

    def test_非法空间技能回退确定性路由(self):
        import json
        from app.agent.harness.planning import plan_turn
        payload = dict(turn_type="new", target_space_ids=["space_unknown"],
                       resolved_question="?", focus_refs=[], skill_id="不存在的技能",
                       missing_fields=[])
        plan = plan_turn("?", visible_spaces=["space_jia"], skills=["fact_answer"],
                         planner=lambda s, p: json.dumps(payload))
        self.assertEqual(plan.plan_source, "fallback")
        self.assertEqual(plan.skill_id, "fact_answer")

    def test_模型故障降级为确定性路由(self):
        from app.agent.harness.planning import plan_turn, TurnPlan
        def boom(s, p):
            raise TimeoutError()
        plan = plan_turn("甲项目的预算是多少？", visible_spaces=["space_jia"],
                         skills=["fact_answer", "compare"], planner=boom)
        self.assertIsInstance(plan, TurnPlan)
        self.assertEqual(plan.skill_id, "fact_answer")
        self.assertEqual(plan.plan_source, "fallback")

    def test_缺字段回退不给空目标(self):
        from app.agent.harness.planning import plan_turn
        plan = plan_turn("甲和乙谁高？", visible_spaces=["space_jia", "space_yi"],
                         skills=["fact_answer", "compare"],
                         planner=lambda s, p: '{"turn_type":"new"}')
        self.assertEqual(plan.plan_source, "fallback")
        self.assertTrue(plan.target_space_ids)  # 不得为空，避免猜首空间


if __name__ == "__main__":
    unittest.main()
