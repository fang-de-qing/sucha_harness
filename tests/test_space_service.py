"""两表模型：权限统一来自项目成员，标签名称直接保存于知识行。"""
import unittest
from app.service.member_service import ApiError
from app.service.space_service import (PUBLIC_SPACE_ID, readable_space_ids,
                                      get_space, can_publish, can_write_candidate)

class SpaceServiceTest(unittest.TestCase):
    def test_readable_projects(self):
        self.assertEqual(readable_space_ids("u_wang"), {PUBLIC_SPACE_ID,"space_jia","space_yi","space_bing"})
        self.assertEqual(readable_space_ids("u_pub"), {PUBLIC_SPACE_ID})
        self.assertEqual(readable_space_ids("u_ghost"), set())

    def test_project_roles(self):
        space=get_space("space_jia")
        self.assertTrue(can_publish(space,"u_zhang"))
        self.assertFalse(can_publish(space,"u_wang"))
        self.assertTrue(can_write_candidate(space,"u_wang"))
        self.assertFalse(can_write_candidate(space,"u_ghost"))

    def test_public_uses_project_roles(self):
        space=get_space(PUBLIC_SPACE_ID)
        self.assertTrue(can_publish(space,"u_pub"))
        self.assertFalse(can_publish(space,"u_zhang"))
        self.assertTrue(can_write_candidate(space,"u_wang"))

class ApplicabilityFilterTest(unittest.TestCase):
    """检索硬过滤的适用范围闸：公共可读 ≠ 通用（任务书 6.3）。"""

    def _item(self, **kw):
        base = {
            "id": "V-test", "project": "general", "scope": "general", "topic": "t",
            "version": "v1", "effective_date": "2026-01-01", "created_at": "",
            "status": "active", "supersedes": "", "source": "", "content": "c",
        }
        base.update(kw)
        return base

    def test_team_general_applies_to_any_project(self):
        from app.capability.retriever import hard_filter
        item = self._item(applicability_type="team_general")
        kept, trace = hard_filter([item], "proj_yi")
        self.assertEqual(len(kept), 1)
        self.assertEqual(trace, [])

    def test_public_jia_case_not_applicable_to_yi(self):
        # 公共空间的甲案例：乙可读，但只适用于甲——乙提问时被 wrong_project 挡下
        from app.capability.retriever import hard_filter
        item = self._item(applicability_type="single_project", applicable_project_id="proj_jia")
        kept, trace = hard_filter([item], "proj_yi")
        self.assertEqual(kept, [])
        self.assertEqual(trace[0]["reason"], "wrong_project")
        kept2, trace2 = hard_filter([item], "proj_jia")
        self.assertEqual(len(kept2), 1)
        self.assertEqual(trace2, [])

    def test_legacy_item_without_applicability_unchanged(self):
        # 旧固定样例无 applicability 字段：行为与旧闸一致（project 闸说了算）
        from app.capability.retriever import hard_filter
        item = self._item(project="proj_jia", scope="project_specific")
        kept, _ = hard_filter([item], "proj_jia")
        self.assertEqual(len(kept), 1)
        kept2, trace2 = hard_filter([item], "proj_yi")
        self.assertEqual(kept2, [])
        self.assertEqual(trace2[0]["reason"], "wrong_project")


if __name__ == "__main__":
    unittest.main()
