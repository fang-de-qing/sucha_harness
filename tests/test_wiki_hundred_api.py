"""百条 RS 在真实事务中经过 HTTP 编译、发布、追溯；摘录编译器为确定性替身。"""
import unittest
from uuid import uuid4
from tests import test_simple_knowledge as support
from app.store import mysql_client


class HundredApi(unittest.TestCase):
    def test_all_rows_traced_and_visible_together(self):
        case=support.SimpleKnowledge()
        case.setUp();self.addCleanup(case.doCleanups)
        token=uuid4().hex[:10]
        ids=['B'+token+str(i) for i in range(100)]
        text=['业务事项'+str(i)+'的限额为'+str(i+100)+'万元。' for i in range(100)]
        source='百条验收'+token
        with mysql_client.mysql_conn() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO source_documents(source_id,name,source_type,content) VALUES(%s,'百条资料','project_plan',%s)",(source,''.join(text)))
            offset=0
            for i,line in enumerate(text):
                cur.execute("INSERT INTO knowledge_contents(id,title,content,type,project_id,source_id,active,`start`,`end`) VALUES(%s,%s,%s,'rule','proj_jia',%s,1,%s,%s)",(ids[i],'专项事项'+str(i),line,source,offset,offset+len(line)))
                offset+=len(line)
        def pages():
            out=case.client.get('/api/wiki/space_jia/pages',headers={'X-User-Id':'u_wang'})
            self.assertEqual(out.status_code,200)
            return out.json()['pages']
        def traced():
            return {r['id']:r for p in pages() for r in p['current']}
        self.assertFalse(set(ids)&traced().keys())
        case.release()
        visible=traced()
        for i,k in enumerate(ids):
            r=visible[k]
            self.assertEqual(''.join(text)[r['start']:r['end']],text[i])
            self.assertEqual(r['source_id'],source)
        claims={k:rev for p in pages() for c in p['claims'] for k,rev in c['revisions'].items()}
        self.assertTrue(all(len(claims[k])==64 for k in ids))

