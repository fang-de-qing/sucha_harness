"""原成员一键回归：通过才关闭，非本人不可代跑。"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from app.service import feedback_store as store
from app.service.member_service import ApiError


class RegressionTests(unittest.TestCase):
    def test_actor_and_pass_gate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store,"ROOT",Path(tmp)), patch.object(
            store,"authorize"), patch.object(store,"query",return_value=[dict(id="NEW")]):
            fid="a"*32
            path=Path(tmp)/(fid+".json")
            event=dict(id=fid,user_id="member",project="proj_jia",space_id="space_jia",question="预算？",
                       status="awaiting_regression",knowledge_ids=["NEW"])
            path.write_text(json.dumps(event),encoding="utf-8")
            with self.assertRaises(ApiError):
                asyncio.run(store.regress("owner",fid))
            with patch("app.agent.harness.control.ask",new=AsyncMock(return_value=dict(
                evidence_ids=["OLD"],clarify_reason="",reply="旧回答"))):
                self.assertFalse(asyncio.run(store.regress("member",fid))["passed"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"],"awaiting_regression")
            with patch("app.agent.harness.control.ask",new=AsyncMock(return_value=dict(
                evidence_ids=["NEW"],clarify_reason="",reply="新回答"))) as replay:
                self.assertTrue(asyncio.run(store.regress("member",fid))["passed"])
                self.assertEqual(replay.call_args.kwargs["space_id"],"space_jia")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"],"resolved")
