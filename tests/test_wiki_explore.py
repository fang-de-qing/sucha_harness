"""两个探索视图收回到当前空间：Wiki 库、原文↔分块。权限在服务端按身份校验。"""
import unittest
from fastapi.testclient import TestClient
from app.controller.server import app
from app.service.wiki_explore import library, source_block_map


class WikiExploreScope(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def get(self, space, path, user):
        return self.client.get('/api/wiki/' + space + path, headers={'X-User-Id': user})

    def test_library_current_space_only(self):
        """甲身份读甲空间只拿到甲空间；服务端按身份校验，不再跨空间汇总。"""
        r = self.get('space_jia', '/library', 'u_chen')
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d['space_id'], 'space_jia')
        self.assertNotIn('spaces', d)
        self.assertTrue(all(p['claims'] or p['current'] for p in d['pages']))

    def test_source_map_current_space_only(self):
        """原文↔分块只返回当前空间数据，字符锚点有序。"""
        r = self.get('space_jia', '/source-map', 'u_chen')
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d['space_id'], 'space_jia')
        self.assertNotIn('spaces', d)
        self.assertTrue(all(b['start'] is None or b['end'] is None or b['start'] <= b['end']
                            for s in d['sources'] for b in s['blocks']))

    def test_cross_space_denied(self):
        """甲身份访问乙空间返回 403，两个视图都不开后门。"""
        for path in ('/library', '/source-map'):
            r = self.get('space_yi', path, 'u_chen')
            self.assertEqual(r.status_code, 403, (path, r.text))

    def test_no_identity_rejected(self):
        for path in ('/library', '/source-map'):
            r = self.client.get('/api/wiki/space_jia' + path, headers={'X-User-Id': ''})
            self.assertEqual(r.status_code, 401, (path, r.text))

    def test_public_space_visible_to_member(self):
        """丙同时可读公共空间和丙项目；成员可读全部四个，逐个空间取数。"""
        self.assertEqual(library('u_zhao', 'space_team_public')['space_id'], 'space_team_public')
        self.assertEqual(library('u_zhao', 'space_bing')['space_id'], 'space_bing')
        for space in ('space_jia', 'space_yi', 'space_bing', 'space_team_public'):
            self.assertEqual(library('u_wang', space)['space_id'], space)

    def test_source_map_excludes_revoked_and_deleted(self):
        """撤回来源整份不展示；已删除分块不展示（读同一屏障）。"""
        from app.service.wiki_release_store import denied, deleted
        data = source_block_map('u_chen', 'space_jia')
        revoked, gone = denied('space_jia'), deleted('space_jia')
        shown = {s['source_id'] for s in data['sources']}
        shown_blocks = {b['id'] for s in data['sources'] for b in s['blocks']}
        self.assertFalse(shown & revoked)
        self.assertFalse(shown_blocks & gone)

    def test_library_matches_single_space_build(self):
        """Wiki 库与单空间 /pages 同源，不额外放宽。"""
        from app.service.wiki_knowledge import build_pages
        from datetime import date
        data = library('u_chen', 'space_jia')
        single = build_pages('u_chen', 'space_jia', date.today())
        self.assertEqual(data['page_count'], len(single['pages']))
        self.assertEqual(data['release_id'], single['release_id'])


if __name__ == '__main__':
    unittest.main()
