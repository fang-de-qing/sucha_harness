"""反馈身份隔离与原题回归关联的负例。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.service import feedback_store as store
from app.service.member_service import ApiError


class FeedbackTests(unittest.TestCase):
    def test_identity_and_regression_binding(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "ROOT", Path(tmp)/"feedback"), patch.object(
            store, "TRACE_DIR", Path(tmp)), patch.object(store, "authorize"), patch.object(
            store, "query", return_value=[dict(project_id="proj_jia", active=True)]):
            original=dict(user_id="reader",asked_project="proj_jia",question="限额多少",evidence_ids=["old"])
            (Path(tmp)/"original.json").write_text(json.dumps(original),encoding="utf-8")
            with self.assertRaises(ApiError):
                store.submit("other","original","错误")
            event=store.submit("reader","original","请更新")
            self.assertEqual(event["status"],"pending_review")
            self.assertEqual(event["source_type"],"feedback")
            with self.assertRaises(ApiError):
                store.resolve("owner",event["id"],"new","missing")
            regression=dict(original,sufficient=True,evidence_ids=["old"])
            path=Path(tmp)/"regression.json"
            path.write_text(json.dumps(regression),encoding="utf-8")
            with self.assertRaises(ApiError):
                store.resolve("owner",event["id"],"new","regression")
            regression["evidence_ids"]=["new"]
            path.write_text(json.dumps(regression),encoding="utf-8")
            self.assertEqual(store.resolve("owner",event["id"],"new","regression")["status"],"resolved")

    def test_submit_ingests_feedback_as_candidate(self):
        """反馈内容以“反馈”来源+信息类型写入两张表，失败不应吞掉反馈事件。"""
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "ROOT", Path(tmp)/"feedback"), patch.object(
            store, "TRACE_DIR", Path(tmp)), patch.object(store, "authorize"), patch.object(
            store, "query", return_value=[dict(project_id="proj_jia", active=True)]):
            original=dict(user_id="reader",asked_project="proj_jia",question="限额多少",evidence_ids=["old"])
            (Path(tmp)/"original.json").write_text(json.dumps(original),encoding="utf-8")
            fake_ingest=dict(created=["V-fb1"],source_id="fb-abc",count=1)
            with patch("app.service.upload_service.upload_material", return_value=fake_ingest) as up:
                event=store.submit("reader","original","请更新为842万")
            self.assertEqual(event["status"],"pending_review")
            self.assertEqual(event["source_type"],"feedback")
            self.assertEqual(event["knowledge_type"],"feedback")
            self.assertEqual(event["source_id"],"fb-abc")
            self.assertEqual(event["knowledge_ids"],["V-fb1"])
            self.assertEqual(up.call_args.kwargs["source_type"],"feedback")
            self.assertEqual(up.call_args.kwargs["knowledge_type"],"feedback")
            self.assertEqual(up.call_args.kwargs["content"],"请更新为842万")

    def test_submit_keeps_event_when_ingest_fails(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "ROOT", Path(tmp)/"feedback"), patch.object(
            store, "TRACE_DIR", Path(tmp)), patch.object(store, "authorize"), patch.object(
            store, "query", return_value=[dict(project_id="proj_jia", active=True)]):
            (Path(tmp)/"original.json").write_text(json.dumps(
                dict(user_id="reader",asked_project="proj_jia",question="限额多少")),encoding="utf-8")
            with patch("app.service.upload_service.upload_material", side_effect=RuntimeError("db down")):
                event=store.submit("reader","original","请更新")
            self.assertEqual(event["status"],"pending_review")
            self.assertIn("ingest_error",event)
