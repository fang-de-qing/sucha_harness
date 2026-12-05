"""统一审核：权限、通过替换、驳回删除范围与反馈标记。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.service import review_service as rv
from app.service.member_service import ApiError
from app.service.knowledge_db import NotFoundError


class ReviewServiceTests(unittest.TestCase):
    def test_approve_requires_owner(self):
        with patch.object(rv, "query", return_value=[dict(project_id="proj_jia", title="预算", active=0)]), \
             patch.object(rv, "authorize", side_effect=ApiError(403, "无权执行该操作")):
            with self.assertRaises(ApiError) as e:
                rv.approve("V1", "member")
            self.assertEqual(e.exception.status, 403)

    def test_approve_does_not_replace_by_default(self):
        with patch.object(rv, "query", return_value=[dict(project_id="proj_jia", title="预算", active=0)]), \
             patch.object(rv, "authorize"), \
             patch.object(rv, "set_activation", return_value=dict(id="V1", active=True)) as act:
            out = rv.approve("V1", "owner")
        self.assertEqual(out["decision"], "approved")
        self.assertIsNone(out["replaced_id"])
        self.assertEqual(act.call_args.kwargs["replace_id"], "")

    def test_approve_replaces_only_when_explicit(self):
        with patch.object(rv, "query", return_value=[dict(project_id="proj_jia", title="预算", active=0)]), \
             patch.object(rv, "authorize"), \
             patch.object(rv, "_same_title_active", return_value=["OLD"]), \
             patch.object(rv, "set_activation", return_value=dict(id="V1", active=True)) as act:
            out = rv.approve("V1", "owner", "OLD")
        self.assertEqual(out["replaced_id"], "OLD")
        self.assertEqual(act.call_args.kwargs["replace_id"], "OLD")

    def test_approve_rejects_already_active(self):
        with patch.object(rv, "query", return_value=[dict(project_id="proj_jia", title="预算", active=1)]), \
             patch.object(rv, "authorize"):
            with self.assertRaises(ApiError):
                rv.approve("V1", "owner")

    def _fake_conn(self, fetched, other_refs=0):
        conn = MagicMock()
        cur = MagicMock()
        conn.__enter__ = MagicMock(return_value=conn)
        conn.__exit__ = MagicMock(return_value=False)
        conn.cursor.return_value.__enter__ = MagicMock(return_value=cur)
        conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        cur.fetchone.side_effect = [fetched, (other_refs,)]
        return conn, cur

    def test_reject_delegates_to_block_deletion_keeping_source(self):
        from app.service import wiki_deletion as wd
        with patch.object(wd, "delete_pending", return_value=dict(
                id="V1", decision="deleted", source_id="fb-x", source_deleted=False)) as dele:
            out = rv.reject("V1", "owner")
        self.assertEqual(out["decision"], "rejected")
        self.assertFalse(out["source_deleted"])
        dele.assert_called_once_with("V1", "owner")

    def test_reject_marks_linked_feedback_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "feedback"
            root.mkdir()
            ev = dict(id="fb1", source_id="fb-x", status="pending_review")
            (root / "fb1.json").write_text(json.dumps(ev), encoding="utf-8")
            other = dict(id="fb2", source_id="fb-y", status="pending_review")
            (root / "fb2.json").write_text(json.dumps(other), encoding="utf-8")
            with patch("app.service.feedback_store.ROOT", root):
                rv._mark_feedback_rejected("fb-x", "owner")
            got = json.loads((root / "fb1.json").read_text(encoding="utf-8"))
            self.assertEqual(got["status"], "rejected")
            self.assertEqual(got["rejected_by"], "owner")
            self.assertEqual(json.loads((root / "fb2.json").read_text(encoding="utf-8"))["status"], "pending_review")


if __name__ == "__main__":
    unittest.main()
