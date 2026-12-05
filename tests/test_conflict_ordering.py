"""冲突话术按 created_at 降序展示；同刻以 id 降序兜底。"""
import asyncio
import unittest

from app.agent.harness.control import answer_step


def _item(item_id: str, stamp: str, amount: str) -> dict:
    return dict(id=item_id, topic="履约保证金", content=f"本期履约保证金为{amount}。",
                source="S1", status="active", created_at=stamp, project="proj_jia",
                effective_date="2026-01-01", wiki_phase="current")


def _reply(old: dict, new: dict) -> str:
    state = dict(question="甲项目本期履约保证金是多少？", verdict="conflict",
                 evidence=[old, new], missing_aspects=[])
    return asyncio.run(answer_step(state))["reply"]


class ConflictOrderingTests(unittest.TestCase):
    def test_按更新时间降序且带时间(self):
        old = _item("D1", "2026-12-01 09:00:00.000000", "31万元")
        new = _item("D2", "2026-12-03 14:35:12.123456", "47万元")
        reply = _reply(old, new)
        self.assertLess(reply.index("D2"), reply.index("D1"), "新的更新时间应排在前")
        self.assertIn("更新时间：2026-12-03 14:35:12.123456", reply)
        self.assertIn("更新时间：2026-12-01 09:00:00.000000", reply)

    def test_同刻按id降序(self):
        a = _item("D1", "2026-12-03 14:35:12.123456", "31万元")
        b = _item("D9", "2026-12-03 14:35:12.123456", "47万元")
        reply = _reply(a, b)
        self.assertLess(reply.index("D9"), reply.index("D1"), "同刻应按 id 降序兜底")

    def test_缺失时间标未知且按id兜底(self):
        a = _item("D1", "", "31万元")
        b = _item("D3", "", "47万元")
        reply = _reply(a, b)
        self.assertLess(reply.index("D3"), reply.index("D1"))
        self.assertEqual(reply.count("更新时间：未知"), 2)

    def test_仍不替提问者选定且保留确认话术(self):
        reply = _reply(_item("D1", "2026-12-01 09:00:00.000000", "31万元"),
                       _item("D2", "2026-12-03 14:35:12.123456", "47万元"))
        self.assertIn("暂不能选定其一", reply)
        self.assertIn("尚未提交确认", reply)
        self.assertIn("请负责人确认", reply)


if __name__ == "__main__":
    unittest.main()
