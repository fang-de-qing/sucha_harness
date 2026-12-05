"""拟发布快照、旧版在线、过时拒绝、替换标记、原子回滚。"""
from unittest import TestCase
from unittest.mock import patch
from tests import test_simple_knowledge as support
from app.service import compiled_wiki as wiki
from app.service.knowledge_db import load_pending_related
from app.store.mysql_client import query,execute


class AtomicActivation(TestCase):
    def setUp(self):
        self.case=c=support.SimpleKnowledge();c.setUp();self.addCleanup(c.doCleanups)
        self.old=c.upload().json()['created'][0]
        c.activate(self.old).raise_for_status()
        self.new=c.upload(source_id=c.sid+'-new',content=c.title+'为842万元。').json()['created'][0]

    def preview(self):
        return self.case.post('knowledge/'+self.new+'/activation-preview',active=True,replace_id=self.old)
    def publish(self,d,user='u_zhang'):
        return self.case.post('wiki/space_jia/publish',user,draft_id=d['draft_id'])
    def status(self):
        r=query('SELECT id,active,replaced_by FROM knowledge_contents WHERE id IN %s',((self.new,self.old),))
        return {x['id']:(bool(x['active']),x['replaced_by']) for x in r}
    def test_transition_and_rollback(self):
        c=self.case
        before=wiki.store.head('space_jia')
        d=self.preview().json()
        self.assertEqual(self.status(),{self.old:(True,None),self.new:(False,None)})
        self.assertEqual(before,wiki.store.head('space_jia'))
        self.assertIn(self.new,[r['id'] for r in load_pending_related('u_wang','proj_jia',c.title)])
        self.assertEqual(self.publish(d,'u_wang').status_code,403)
        self.publish(d).raise_for_status()
        self.assertEqual(self.status(),{self.old:(False,self.new),self.new:(True,None)})
        rows={r['id']:r for r in load_pending_related('u_wang','proj_jia',c.title)}
        self.assertNotIn(self.new,rows);self.assertEqual(rows[self.old]['status'],'replaced')
        self.assertEqual(rows[self.old]['replaced_by'],self.new)
        self.assertEqual(self.publish(d).status_code,409)
        c.post('wiki/space_jia/rollback',release_id=d['draft_id']).raise_for_status()
        self.assertEqual(self.status(),{self.old:(True,None),self.new:(False,None)})
        self.assertEqual(wiki.store.head('space_jia'),before)
    def test_failure_and_stale_leave_both_unchanged(self):
        before=wiki.store.head('space_jia');states=self.status()
        with patch.object(wiki,'compile_book',side_effect=RuntimeError('断开')):
            self.assertEqual(self.preview().status_code,503)
        d=self.preview().json()
        execute("UPDATE knowledge_contents SET title=CONCAT(title,'已修改') WHERE id=%s",(self.new,))
        self.assertEqual(self.publish(d).status_code,409)
        self.assertEqual(wiki.store.head('space_jia'),before);self.assertEqual(self.status(),states)

    def test_artifact_failure_rolls_back_rs_writes(self):
        from app.service import wiki_release_store as store
        from contextlib import contextmanager
        existing=store.mysql_conn
        @contextmanager
        def transaction():
            with existing() as conn, conn.cursor() as cur:
                cur.execute('SAVEPOINT test_publish')
                try:yield conn
                except BaseException:
                    cur.execute('ROLLBACK TO SAVEPOINT test_publish')
                    raise
                finally:cur.execute('RELEASE SAVEPOINT test_publish')
        before=self.status();head=store.head('space_jia');d=self.preview().json()
        def fail(path,data):
            self.assertEqual(self.status()[self.new][0],True)
            raise OSError('模拟写盘错误')
        with patch.object(store,'mysql_conn',transaction),patch.object(wiki,'save',side_effect=fail):
            self.assertEqual(self.publish(d).status_code,503)
        self.assertEqual(before,self.status());self.assertEqual(head,store.head('space_jia'))
