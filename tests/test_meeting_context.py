"""澄清弹窗与会议追问共享同一会话，后一轮必须重新读取来源。"""
import unittest
from uuid import uuid4
from unittest.mock import patch
from app.agent.harness.control import ask
from tests.test_evidence_completion import _task
from tests.support.longform_env import longform_env


class MeetingContext(unittest.IsolatedAsyncioTestCase):
    async def test_选择会议后自然追问(self):
        tasks = [_task("LF-01"), _task("LF-02")]
        fixture = dict(sources=[t["sources"][0] for t in tasks])
        kwargs = dict(session_id=uuid4().hex, user_id="u_jia", space_id="space_jia")
        with longform_env(fixture), patch("app.agent.workflow.answer.complete", side_effect=TimeoutError):
            first = await ask("甲项目8月29日的会议讲了什么？", **kwargs)
            choices = first["clarification_choices"]
            pick = next(c for c in choices if c["value"] == "SRC-LF-02")
            self.assertIn("附件", pick["label"])
            second = await ask(pick["value"], **kwargs)
            self.assertIn("KB-LF2-001", second["evidence_ids"])
            third = await ask("那谁负责跟进？", **kwargs)
            self.assertTrue(third["evidence_ids"])
            self.assertTrue(all(k.startswith("KB-LF2-") for k in third["evidence_ids"]))
            self.assertTrue(any(r["name"] == "source_read" for r in third["tool_results"]))
