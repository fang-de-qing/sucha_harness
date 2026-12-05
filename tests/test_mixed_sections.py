"""混合来源只按明确结构建议类别；原文区间始终可还原。"""
import unittest
from app.service.ingest_service import candidate_kind, split_to_chunks


class SectionTests(unittest.TestCase):
    def test_fenced_heading_and_override(self):
        s = "# 操作说明\r\n打开终端。\r\n~~~\r\n# 历史经验\r\n~~~\r\n## 提交\r\n按保存。\r\n# 附件\r\n备注。"
        for source in ("product_doc","project_plan","case","meeting_note","group_chat"):
            with self.subTest(source=source):
                cs = split_to_chunks(source,s)
                self.assertEqual([c["section_path"] for c in cs],[["操作说明"],["操作说明","提交"],["附件"]])
                self.assertTrue(all(c["text"] == s[c["start"]:c["end"]] for c in cs))
                self.assertEqual([candidate_kind("uncategorized",c["section_path"]) for c in cs],
                                 ["operation","operation","uncategorized"])
                self.assertTrue(all(candidate_kind("lesson",c["section_path"])=="lesson" for c in cs))
