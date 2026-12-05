"""当前唯一检索方案：Wiki 主检索、关键词补查，无向量模块。"""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch
from app.agent.harness.planner import replan_plan
from app.agent.harness.tools.knowledge import knowledge_search_handler, KnowledgeSearchArgs

class WikiOnly(unittest.TestCase):
    def test_keyword_fallback(self):
        plan=replan_plan("预算", "proj_jia", "u", "", "wiki")
        self.assertEqual(plan[0]["tool"],"knowledge_search")
        with patch("app.service.knowledge_db.load_retrievable_items",return_value=[]):
            result=knowledge_search_handler(KnowledgeSearchArgs(question="预算",project="proj_jia"))
        self.assertEqual(result["used_backends"],["keyword"])
        self.assertEqual(result["candidates"],[])

    def test_removed_backend_rejected(self):
        with patch("app.service.knowledge_db.load_retrievable_items",return_value=[]):
            with self.assertRaises(ValueError):
                knowledge_search_handler(KnowledgeSearchArgs(question="预算",backend="milvus"))

    def test_vector_implementation_and_dependency_removed(self):
        root=Path(__file__).resolve().parents[1]
        self.assertFalse((root/"requirements-vector.txt").exists())
        for module in ["app.capability.vector_search","app.capability.vector_index"]:
            self.assertIsNone(importlib.util.find_spec(module))
