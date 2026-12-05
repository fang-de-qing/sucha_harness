"""进程内验证在线请求与切分边界，不启动监听端口。"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import HTTPException
from app.controller.server import ChatDTO, chat
from app.config.settings import settings
from app.service.ingest_service import split_to_chunks


class GuardTests(unittest.TestCase):
    def test_online_without_database(self):
        with patch.object(type(settings.mysql), "configured", new_callable=PropertyMock, return_value=False), patch("app.agent.workflow.pipeline.triage_node") as node:
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(chat(ChatDTO(question="甲项目预算？"), "甲成员"))
            self.assertEqual(caught.exception.status_code, 503)
            node.assert_not_called()

    def test_source_span_limit(self):
        for gap in ("\n" * 20, "\r\n" * 20):
            text = "甲" * 300 + gap + "乙" * 290
            chunks = split_to_chunks("product_doc", text)
            self.assertEqual([len(c["text"]) for c in chunks], [300, 290])
            for c in chunks:
                self.assertEqual(c["text"], text[c["start"]:c["end"]])
