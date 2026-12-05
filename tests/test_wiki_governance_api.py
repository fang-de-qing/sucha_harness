"""真实 MySQL 事务回滚：专题闭环、撤回失效、审计与巡检权限。"""
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, AsyncMock
from tests import test_simple_knowledge as support
from app.service import compiled_wiki as wiki
from app.service.trace_store import write_trace
from app.store.mysql_client import query


class GovernanceAPI(TestCase):
    def setUp(self):
        self.case=c=support.SimpleKnowledge();c.setUp();self.addCleanup(c.doCleanups)
        self.kid=c.upload().json()['created'][0]
        c.activate(self.kid).raise_for_status()
        self.traces=Path(c.stack.enter_context(tempfile.TemporaryDirectory()))
        c.stack.enter_context(patch('app.service.trace_store.TRACE_DIR',self.traces))
        self.release=wiki.store.head('space_jia')
        write_trace('save-answer-test',dict(user_id='u_wang',space_id='space_jia',
            question='霜桥限额是什么',reply=c.title+'为731万元。',
            publication_status=dict(route='answer'),wiki_releases={'space_jia':self.release},
            evidence=[dict(id=self.kid)]))

    def save(self,user='u_wang'):
        return self.case.post('wiki/space_jia/answers',user,run_id='save-answer-test',title='霜桥问答专题')

    def listing(self,user='u_wang'):
        return self.case.client.get('/api/wiki/space_jia/answers',headers={'X-User-Id':user})

    def test_answer_review_dedup_and_source_revocation(self):
        c=self.case
        with patch('app.service.llm_wiki_compiler.complete',new=AsyncMock(side_effect=AssertionError('不可调用模型'))):
            first=self.save();first.raise_for_status();tid=first.json()['id']
            self.assertEqual(tid,self.save().json()['id'])
            self.assertEqual(query('SELECT COUNT(*) n FROM wiki_saved_answers WHERE id=%s',(tid,))[0]['n'],1)
            self.assertEqual(self.listing().json()['items'][0]['status'],'draft')
            path='wiki/space_jia/answers/'+tid+'/decision'
            self.assertEqual(c.post(path,'u_wang',approve=True).status_code,403)
            c.post(path,approve=True,reason='核对原文后沉淀').raise_for_status()
            self.assertEqual(self.listing().json()['items'][0]['status'],'published')
            from app.service.wiki_knowledge import search_pages
            result=search_pages('u_wang','proj_jia','霜桥问答专题','2026-12-04')
            self.assertIn(self.kid,[r['item']['id'] for r in result['candidates']])
            self.assertFalse(any(r['item']['id'].startswith('answer-') for r in result['candidates']))
            c.post('knowledge/withdraw',space_id='space_jia',source_id=c.sid).raise_for_status()
            visible=self.listing().json()['items']
            topic=next(t for t in visible if t['id']==tid)
            self.assertEqual(topic['status'],'invalid')
            self.assertNotIn('answer',topic)
            self.assertEqual(self.save().status_code,409)
        self.assertEqual(self.listing('u_zhao').status_code,403)

    def test_owner_operations_and_zero_model_lint_decisions(self):
        c=self.case
        path='/api/wiki/space_jia/operations'
        self.assertEqual(c.client.get(path,headers={'X-User-Id':'u_wang'}).status_code,403)
        operations=c.client.get(path,headers={'X-User-Id':'u_zhang'}).json()
        self.assertIn('激活',[r['operation'] for r in operations['items']])
        self.assertTrue((wiki.folder('space_jia')/'operations'/'log.md').exists())
        self.assertTrue((wiki.folder('space_jia')/'versions'/self.release/'index.md').exists())
        self.assertTrue((wiki.folder('space_jia')/'versions'/self.release/'changes.md').exists())
        self.assertEqual(c.post('wiki/space_jia/lint','u_wang').status_code,403)
        report=c.post('wiki/space_jia/lint');report.raise_for_status()
        self.assertEqual(report.json()['model_calls'],0)
        f=report.json()['findings'][0]
        decision='wiki/space_jia/lint/'+f['id']+'/decision'
        self.assertEqual(c.post(decision,status='dismissed',reason='').status_code,422)
        c.post(decision,status='acknowledged',reason='负责人已确认需核对').raise_for_status()
        again=c.post('wiki/space_jia/lint').json()
        self.assertEqual(next(x for x in again['findings'] if x['id']==f['id'])['status'],'acknowledged')

    def test_stale_draft_cannot_be_approved_or_leak_body(self):
        c=self.case;tid=self.save().json()['id']
        c.activate(self.kid,active=False).raise_for_status()
        result=c.post('wiki/space_jia/answers/'+tid+'/decision',approve=True)
        self.assertEqual(result.status_code,409)
        self.assertNotIn('answer',next(x for x in self.listing().json()['items'] if x['id']==tid))

    def test_other_users_run_and_nonanswer_cannot_be_saved(self):
        self.assertEqual(self.save('u_zhang').status_code,403)
        path=self.traces/'save-answer-test.json'
        trace=json.loads(path.read_text(encoding='utf-8'))
        trace['publication_status']['route']='clarify'
        path.write_text(json.dumps(trace),encoding='utf-8')
        self.assertEqual(self.save().status_code,409)
