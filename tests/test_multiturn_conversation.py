"""整段对话级验收：A/B/C 三段原话按同会话顺序跑，检查语义而非单函数。

失败判定：
- A 三轮都笼统澄清 / 第二轮退化成 fact_answer 只答甲 / 第三轮引用甲冒充乙；
- C 第二轮把同金额通用资料当成上轮预算事项的归属。
"""
import unittest
from uuid import uuid4

from app.agent.harness.control import ask
from app.service import session_store
from tests.support.multiturn_env import multiturn_env

A_SPACES = ["space_jia", "space_yi"]
UA = dict(user_id="u_wang", space_ids=A_SPACES, space_id="space_jia")


class LiveConversationABC(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sid = uuid4().hex

    def tearDown(self):
        for key in list(session_store._SESSIONS):
            if isinstance(key, tuple) and self.sid in key:
                session_store.drop(key)

    async def _ask(self, question, **kw):
        opts = dict(UA)
        opts.update(kw)
        with multiturn_env():
            return await ask(question, session_id=self.sid, **opts)

    async def test_A_补槽保持甲乙比较任务(self):
        first = await self._ask("甲项目和乙项目谁的投放预算高？")
        self.assertEqual(first.get("skill"), "compare", "首轮应是比较")
        self.assertEqual(set(first.get("compare_targets") or []), {"proj_jia", "proj_yi"})

        second = await self._ask("按当前已批的投放预算比。")
        self.assertEqual(second.get("skill"), "compare",
                         "补槽不是新问题，必须用规划的 compare，不得退化 fact_answer")
        self.assertEqual(set(second.get("compare_targets") or []), {"proj_jia", "proj_yi"},
                         "补槽必须继承甲乙双方")
        self.assertIn("已批", second.get("resolved_question", ""), "还原问题要带新增口径")

    async def test_B_显式对象锁乙不回甲(self):
        await self._ask("甲项目和乙项目谁的投放预算高？")
        await self._ask("按当前已批的投放预算比。")
        third = await self._ask("那乙项目当前有多少？")
        targets = set(third.get("compare_targets") or [])
        evidence_projects = {e.get("project") for e in third.get("evidence", [])}
        self.assertNotIn("甲项目当前投放预算为180万元", third.get("reply", ""),
                         "明确改成乙之后不得再答甲的金额")
        self.assertNotIn("V-JIA-180", third.get("evidence_ids") or [],
                         "不得拿甲证据冒充乙")
        # 允许说明缺乙或只答乙，不允许把甲写进还原问题。
        self.assertNotIn("甲项目", third.get("resolved_question", ""))

    async def test_C_指代绑定上轮事实而非同金额通用资料(self):
        first = await self._ask("甲项目的当前投放预算是多少？",
                                space_ids=["space_jia"], space_id="space_jia")
        self.assertIn("V-JIA-180", first.get("evidence_ids") or [])
        second = await self._ask("这笔钱是哪个项目的？",
                                 space_ids=["space_jia"], space_id="space_jia")
        self.assertIn("V-JIA-180", second.get("evidence_ids") or [],
                      "必须绑定上轮实际采用的证据条目")
        self.assertNotIn("V-GENERAL-180", second.get("evidence_ids") or [],
                         "同金额的通用资料不得顶替上轮事实")
        self.assertIn("甲", second.get("reply", ""), "归属答复必须指向甲项目")


if __name__ == "__main__":
    unittest.main()
