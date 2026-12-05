"""待激活相关记录：仅展示，不进证据链的隔离测试。"""
import unittest
from unittest.mock import patch

from app.service import knowledge_db as db


def fake_row(kid, topic, content, project="proj_jia", active=0, updated="2026-11-30 10:00:00",
             knowledge_type="rule", source_type="project_plan"):
    return dict(id=kid, title=topic, type=knowledge_type, project_id=project, source_id="s-"+kid,
                content=content, active=active, updated_at=updated,
                name="来源-"+kid, source_type=source_type, generated_at="2026-11-30 09:00:00")


class PendingRelatedTests(unittest.TestCase):
    def setUp(self):
        self.spaces = patch("app.service.space_service.list_spaces_for_user",
                            return_value=[dict(space_id="space_jia", project_id="proj_jia", name="甲项目")])
        self.spaces.start()
        self.addCleanup(self.spaces.stop)

    ROWS = [
        fake_row("P1", "预算", "甲项目预算为842万元"),
        fake_row("P2", "预算", "甲项目预算为900万元", updated="2026-11-29 10:00:00"),
        fake_row("P3", "返利", "甲项目返利比例为17%"),
        fake_row("T1", "功能说明", "甲项目支持预算查询与结算跟踪"),   # 正文命中、标题不命中
        fake_row("T2", "预算决议", "决定：同意，由周九执行"),          # 标题命中、正文不命中
        fake_row("A1", "预算", "甲项目预算为731万元", active=1),
        fake_row("Y1", "预算", "乙项目预算为956万元", project="proj_yi"),
    ]

    def test_only_current_project_pending_and_keyword(self):
        with patch.object(db, "projects_of_user", return_value={"proj_jia": "member", "proj_yi": "member"}), \
             patch.object(db, "query", return_value=self.ROWS):
            got = db.load_pending_related("u", "proj_jia", "甲项目预算是多少")
        ids = [i["id"] for i in got]
        self.assertEqual(ids, ["P1", "P2","T1","T2"])          # 不含单边命中/别项目/已激活/无关主题
        self.assertTrue(all(i["status"] == "pending" for i in got))
        self.assertTrue(all(i.get("published_at") for i in got))  # 信息发布时间带出

    def test_feedback_candidate_shown_even_if_note_lacks_topic(self):
        """用户提交的反馈：标题即原问题、正文只是备注，正文不含主题词也要召回。"""
        rows = [
            fake_row("FB1", "反馈：甲项目预算是多少", "其实是200万",   # 反馈：标题命中、正文无主题词
                     knowledge_type="feedback", source_type="feedback"),
            fake_row("FB2", "反馈：甲项目预算是多少", "改为180万",
                     knowledge_type="feedback", source_type="feedback"),
            fake_row("T2", "预算决议", "决定：同意，由周九执行"),        # 普通候选：标题命中、正文无主题词→排除
            fake_row("T1", "功能说明", "甲项目支持预算查询"),           # 普通候选：正文命中、标题不命中→排除
        ]
        with patch.object(db, "projects_of_user", return_value={"proj_jia": "member"}), \
             patch.object(db, "query", return_value=rows):
            got = db.load_pending_related("u", "proj_jia", "甲项目预算是多少")
        ids = [i["id"] for i in got]
        self.assertEqual(ids, ["FB1", "FB2","T2","T1"])   # 两条反馈都在，普通单边命中仍排除
        self.assertTrue(all(i["status"] == "pending" for i in got))

    def test_no_permission_and_unknown_project_return_empty(self):
        with patch.object(db, "projects_of_user", return_value={"proj_jia": "member"}), \
             patch.object(db, "query", return_value=self.ROWS) as q:
            self.assertEqual(db.load_pending_related("u", "proj_yi", "预算"), [])
            self.assertEqual(db.load_pending_related("u", "proj_jia", ""), [])
        q.assert_not_called()

    def test_all_matches_beyond_old_limit(self):
        rows = [fake_row("P%02d" % i, "预算", "甲项目预算说明", updated="2026-11-%02d 10:00:00" % (i % 28 + 1))
                for i in range(35)]
        with patch.object(db, "projects_of_user", return_value={"proj_jia": "member"}), \
             patch.object(db, "query", return_value=rows):
            got = db.load_pending_related("u", "proj_jia", "预算")
        self.assertEqual(len(got), 35)
        self.assertTrue(all("预算" in x["matched_keywords"] and x["updated_at"] for x in got))

    def test_ask_returns_pending_related_without_polluting_evidence(self):
        """独立字段带候选；evidence/evidence_ids 只含生效证据。"""
        from app.agent.harness.control import ask
        from dataclasses import replace
        import app.agent.harness.control as control
        from types import SimpleNamespace
        fake_settings = SimpleNamespace(
            mysql=SimpleNamespace(configured=True),
            retrieval=control.settings.retrieval, llm=control.settings.llm)
        pending = [dict(id="P1", status="pending", topic="预算", content="待激活的842万元")]
        active = dict(id="A1", status="active", topic="预算", content="现行731万元", source="来源")
        with patch.object(control, "settings", fake_settings), \
             patch("app.agent.harness.control.run_harness", return_value={
                 "asked_project": "proj_jia", "question": "预算", "evidence": [active],
                 "reply": "现行731万元", "backend": "llm:qwen-flash"}), \
             patch("app.service.knowledge_db.load_retrievable_items", return_value=[active]), \
             patch("app.service.knowledge_db.load_pending_related", return_value=pending), \
             patch("app.service.trace_store.write_trace", return_value=None):
            out = __import__("asyncio").run(ask("预算", user_id="u"))
        self.assertEqual(out["pending_related"], pending)
        self.assertEqual(out["evidence_ids"], ["A1"])
        self.assertEqual(out["evidence"], [active])
        self.assertNotIn("P1", str(out["evidence_ids"]))


if __name__ == "__main__":
    unittest.main()
