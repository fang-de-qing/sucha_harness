"""分块删除与状态转换验收：独立激活、取消激活、删除屏障、回滚与权限。"""
from tests import test_simple_knowledge as support
from app.store.mysql_client import query
from app.service.knowledge_db import load_retrievable_items, load_pending_related
from app.service import compiled_wiki as wiki
from app.service.wiki_release_store import deleted as deleted_blocks


class BlockDeletion(support.SimpleKnowledge):
    def _two_blocks(self):
        """同一来源切出 A、B 两条未激活候选。"""
        body = dict(project='proj_jia', topic=self.title, source_name='霜桥说明',
                    source_id=self.sid, source_type='project_plan', knowledge_type='rule',
                    content='## 预算\n' + self.title + '为842万元。\n## 进度\n12月15日启动。',
                    generated_at=self.generated)
        out = self.post('upload', **body)
        self.assertEqual(out.status_code, 200, out.text)
        return out.json()['created']

    def _activate(self, kid):
        r = self.activate(kid)
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def test_independent_activation_no_auto_replace(self):
        """A、B 同标题可并存，独立激活不自动替换。"""
        kids = self._two_blocks()
        self.assertGreaterEqual(len(kids), 2)
        a, b = kids[0], kids[1]
        self._activate(a)
        self._activate(b)
        rows = {r['id']: r for r in query(
            'SELECT id,active,replaced_by FROM knowledge_contents WHERE id IN %s', ((a, b),))}
        self.assertTrue(rows[a]['active'])
        self.assertTrue(rows[b]['active'])
        self.assertIsNone(rows[a]['replaced_by'])
        self.assertIsNone(rows[b]['replaced_by'])

    def test_deactivate_then_delete_barrier(self):
        """取消激活后按关键词仍可见于参考栏；删除后所有入口都不返回。"""
        kids = self._two_blocks()
        a = kids[0]
        self._activate(a)
        self.assertIn(a, {r['id'] for r in load_retrievable_items('u_wang')})
        self.assertEqual(self.activate(a, active=False).status_code, 200)
        # 取消激活后退出正式依据，但仍可按关键词命中未激活参考栏
        self.assertNotIn(a, {r['id'] for r in load_retrievable_items('u_wang')})
        self.assertIn(a, {r['id'] for r in load_pending_related('u_wang', 'proj_jia', self.title)})
        # 删除未激活候选
        r = self.post('knowledge/' + a + '/decision', approve=False)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()['source_deleted'])
        self.assertIn(a, deleted_blocks('space_jia'))
        self.assertFalse(query('SELECT id FROM knowledge_contents WHERE id=%s', (a,)))
        # 来源原文与兄弟分块保留
        self.assertTrue(query('SELECT source_id FROM source_documents WHERE source_id=%s', (self.sid,)))
        self.assertTrue(query('SELECT id FROM knowledge_contents WHERE source_id=%s', (self.sid,)))
        # 所有读取入口不返回已删除分块
        self.assertNotIn(a, {r['id'] for r in load_retrievable_items('u_wang')})
        self.assertNotIn(a, {r['id'] for r in load_pending_related('u_wang', 'proj_jia', self.title)})

    def test_active_cannot_be_deleted(self):
        kids = self._two_blocks()
        a = kids[0]
        self._activate(a)
        r = self.post('knowledge/' + a + '/decision', approve=False)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('取消激活', r.text)
        self.assertTrue(query('SELECT id FROM knowledge_contents WHERE id=%s', (a,)))
        self.assertNotIn(a, deleted_blocks('space_jia'))

    def test_deleted_block_not_reintroduced_by_rollback(self):
        """删除后回滚到含该分块的旧版本必须拒绝。"""
        kids = self._two_blocks()
        a = kids[0]
        self._activate(a)
        old_head = wiki.store.head('space_jia')
        self.assertEqual(self.activate(a, active=False).status_code, 200)
        new_head = wiki.store.head('space_jia')
        self.assertNotEqual(old_head, new_head)
        self.assertEqual(self.post('knowledge/' + a + '/decision', approve=False).status_code, 200)
        # 当前版是 new_head，其父版 old_head 含已删除的 a -> 回滚应被拒绝
        r = self.post('wiki/space_jia/rollback', release_id=new_head)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn('已删除', r.text)
        self.assertEqual(wiki.store.head('space_jia'), new_head)

    def test_deleted_cannot_be_reactivated_edited_or_approved(self):
        kids = self._two_blocks()
        a = kids[0]
        self._activate(a)
        self.assertEqual(self.activate(a, active=False).status_code, 200)
        self.assertEqual(self.post('knowledge/' + a + '/decision', approve=False).status_code, 200)
        self.assertIn(self.activate(a).status_code, (404, 409))
        r = self.client.put('/api/knowledge/' + a,
                            json=dict(title=self.title, content='改过的正文', type='rule'),
                            headers={'X-User-Id': 'u_zhang'})
        self.assertIn(r.status_code, (404, 409), r.text)
        self.assertEqual(self.post('knowledge/' + a + '/decision', approve=True).status_code, 404)

    def test_permission_and_cross_space_guard(self):
        kids = self._two_blocks()
        a = kids[0]
        self._activate(a)
        self.assertEqual(self.activate(a, active=False).status_code, 200)
        # 成员与跨项目负责人都无权删除甲项目知识
        self.assertEqual(self.post('knowledge/' + a + '/decision', user='u_wang', approve=False).status_code, 403)
        self.assertEqual(self.post('knowledge/' + a + '/decision', user='u_li', approve=False).status_code, 403)
        self.assertNotIn(a, deleted_blocks('space_jia'))
        self.assertTrue(query('SELECT id FROM knowledge_contents WHERE id=%s', (a,)))

    def test_review_board_owner_query_not_type_error(self):
        """审核台以负责人身份按 project_id 查询必须 200，且过滤已删分块。

        回归：list_review_items 曾把 resolve_space 返回的 space 字典当 space_id
        传给 pymysql，触发 TypeError: dict can not be used as parameter（500）。
        """
        kids = self._two_blocks()
        a, b = kids[0], kids[1]
        # 未删除时审核台应列出两条候选
        before = self.client.get('/api/projects/proj_jia/reviews',
                                 headers={'X-User-Id': 'u_zhang'})
        self.assertEqual(before.status_code, 200, before.text)
        ids = {it['id'] for it in before.json()['candidates']}
        self.assertIn(a, ids)
        self.assertIn(b, ids)
        # 删除 a 后，审核台不再返回它，但兄弟分块 b 仍在
        self.assertEqual(self.activate(a).status_code, 200)
        self.assertEqual(self.activate(a, active=False).status_code, 200)
        self.assertEqual(self.post('knowledge/' + a + '/decision', approve=False).status_code, 200)
        after = self.client.get('/api/projects/proj_jia/reviews',
                                headers={'X-User-Id': 'u_zhang'})
        self.assertEqual(after.status_code, 200, after.text)
        ids = {it['id'] for it in after.json()['candidates']}
        self.assertNotIn(a, ids)
        self.assertIn(b, ids)
