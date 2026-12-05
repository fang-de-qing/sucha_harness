"""在临时库验证权限和版本切换，无网络、无端口。"""
import shutil
import sys
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.capability.knowledge_store import KnowledgeStore
from app.config.settings import settings
from tests.support.governed_knowledge import publish, search


class GovernanceTest(unittest.TestCase):
    def test_permission_and_time(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "演示.json"
            shutil.copyfile(settings.paths.knowledge_file, path)
            store = KnowledgeStore(path)
            def ids(actor, project, day):
                return [r["id"] for r in search(store, actor, project, "投放预算", day)]
            args = (store, "甲负责人", "项目A", "KB-A-002", "2026-12-01", "投放预算为200万元", "预算确认通知")
            before = dict(store.by_id("KB-A-002"))
            b_before = ids("双项目成员", "项目B", "2026-12-01")
            with self.assertRaises(PermissionError):
                ids("甲成员", "项目B", "2026-09-01")
            with self.assertRaises(PermissionError):
                publish(store, "甲成员", *args[2:])
            new = publish(*args)
            store.reload()
            self.assertEqual(store.by_id("KB-A-002"), before)
            self.assertIn("KB-A-002", ids("甲成员", "项目A", "2026-11-30"))
            self.assertNotIn(new["id"], ids("甲成员", "项目A", "2026-11-30"))
            self.assertIn(new["id"], ids("甲成员", "项目A", "2026-12-01"))
            self.assertNotIn("KB-A-002", ids("甲成员", "项目A", "2026-12-01"))
            self.assertIn("KB-A-001", ids("甲成员", "项目A", "2026-10-01"))
            self.assertEqual(b_before, ids("双项目成员", "项目B", "2026-12-01"))
            with self.assertRaises(ValueError):
                publish(*args)
