"""内存压缩会话测试：摘要缓冲、最近轮保留、指代所需上下文。纯单元，不碰库。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.service import session_store


class SessionStoreTests(unittest.TestCase):
    SID = "sess-test-1"

    def tearDown(self):
        session_store.drop(self.SID)
        for spaces in (("space_jia", "space_yi"), ("space_jia", "space_bing")):
            session_store.drop(session_store.scope_key("qa", "u_test", spaces, self.SID))

    def _record_n(self, n):
        for i in range(n):
            session_store.record(
                self.SID,
                question=f"第{i}轮问题",
                asked_project="proj_jia" if i % 2 == 0 else "proj_yi",
                evidence_ids=[f"V-{i}"],
                as_of_date="2026-11-29",
            )

    def test_recent_turns_kept_full(self):
        self._record_n(10)
        ctx = session_store.context(self.SID)
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["summary"], "")
        self.assertEqual(len(ctx["recent_questions"]), session_store.FULL_KEEP)
        self.assertEqual(ctx["recent_questions"], [f"第{i}轮问题" for i in range(10)])

    def test_summary_compressed_for_old_turns(self):
        self._record_n(11)
        ctx = session_store.context(self.SID)
        self.assertEqual(ctx["recent_questions"][0], "第1轮问题")
        # 第十一轮起最旧问题折进摘要，带"此前讨论过"前缀与项目名
        self.assertIn("此前讨论过", ctx["summary"])
        self.assertIn("proj_jia:第0轮问题", ctx["summary"])
        # 摘要里不应再出现最近 10 轮
        self.assertNotIn("第4轮问题", ctx["summary"])

    def test_last_project_for_pronoun_resolution(self):
        self._record_n(2)  # 最后一轮 i=1 → proj_yi
        ctx = session_store.context(self.SID)
        self.assertEqual(ctx["last_project"], "proj_yi")

    def test_empty_session_id_is_noop(self):
        session_store.record("", question="x", asked_project="p", evidence_ids=[], as_of_date="")
        self.assertIsNone(session_store.context(""))

    def test_上下文预算与隔离(self):
        for i in range(25):
            session_store.record(self.SID,question="长"*1500,asked_project="甲",evidence_ids=["旧依据"],as_of_date="")
        ctx=session_store.context(self.SID)
        self.assertEqual(list(map(len,ctx["recent_questions"])),[80]*9+[1000])
        self.assertEqual(ctx["summary"].count("甲:"),10)
        self.assertNotIn("旧依据",str(ctx))
        self.assertIsNone(session_store.context(("其他用户","乙",self.SID)))

    def test_drop_clears(self):
        self._record_n(2)
        session_store.drop(self.SID)
        self.assertIsNone(session_store.context(self.SID))

    def test_scope_key_covers_full_multiselect_set(self):
        ab = session_store.scope_key("qa", "u_test", ["space_yi", "space_jia"], self.SID)
        ab_sorted = session_store.scope_key("qa", "u_test", ["space_jia", "space_yi"], self.SID)
        ac = session_store.scope_key("qa", "u_test", ["space_jia", "space_bing"], self.SID)
        self.assertEqual(ab, ab_sorted, "集合换序必须等价")
        self.assertNotEqual(ab, ac, "甲＋乙与甲＋丙不得共用会话键")
        single = session_store.scope_key("qa", "u_test", ["space_jia"], self.SID)
        self.assertEqual(single, ("qa", "u_test", "space_jia", self.SID),
                         "单空间仍用旧键，兼容既有取证与待办")
        legacy = session_store.scope_key("qa", "u_test", [], self.SID)
        self.assertEqual(legacy, ("qa", "u_test", "", self.SID),
                         "无空间历史会话仍用空串占位，追问继承不能丢")

    def test_prompt_isolated_by_scope(self):
        ab = session_store.scope_key("qa", "u_test", ["space_jia", "space_yi"], self.SID)
        ac = session_store.scope_key("qa", "u_test", ["space_jia", "space_bing"], self.SID)
        prompt = dict(question="甲项目和乙项目谁高？", options=["甲"], space="space_jia")
        session_store.exchange_prompt(ab, prompt)
        self.assertIsNone(session_store.exchange_prompt(ac),
                          "另一多选范围不得读到本范围待办")
        self.assertEqual(session_store.exchange_prompt(ab), prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
