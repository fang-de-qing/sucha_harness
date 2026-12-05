"""精简知识与来源模型：真实 MySQL、事务回滚、当前激活语义。"""
import asyncio
import tempfile
import shutil
from pathlib import Path
import json
import unittest
from contextlib import ExitStack,nullcontext
from datetime import datetime,date,timedelta
from uuid import uuid4
from unittest.mock import patch,AsyncMock
from fastapi.testclient import TestClient
from app.controller.server import app
from app.store.mysql_client import connect,query
from app.service.knowledge_db import load_retrievable_items


class SimpleKnowledge(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        conn=connect();self.stack.callback(conn.close);self.stack.callback(conn.rollback)
        for module in ('app.store.mysql_client','app.service.knowledge_db','app.service.source_lifecycle','app.service.upload_service','app.service.wiki_release_store','app.service.wiki_deletion'):
            self.stack.enter_context(patch(module+'.mysql_conn',lambda *a,**kw:nullcontext(conn)))
        from app.service import compiled_wiki as wiki
        from scripts.migrate_active_wiki import quoted_pages
        self.wiki=wiki
        root=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for space in ('space_jia','space_yi','space_team_public','space_bing'):
            current=wiki.store.head(space)
            if current:
                src=wiki.folder(space)/'versions'/(current+'.json')
                dst=root/src.relative_to(wiki.ROOT);dst.parent.mkdir(parents=True,exist_ok=True)
                # 活动版本可能是差分，测试基线必须是可独立读取的完整检查点。
                wiki.save(dst,dict(wiki.read(space,current),_delta_depth=0))
        self.stack.enter_context(patch.object(wiki,'ROOT',root))
        self.stack.enter_context(patch.object(wiki,'compile_book',quoted_pages))
        self.client=self.stack.enter_context(TestClient(app))
        self.sid='doc-'+uuid4().hex
        self.title='霜桥验收限额'+uuid4().hex[:6]
        self.generated='2024-03-10T09:30:00'

    def post(self,path,user='u_zhang',**body):
        if path == 'chat':
            body.setdefault('space_id', 'space_jia')
        return self.client.post('/api/'+path,json=body,headers={'X-User-Id':user})

    def upload(self,*,user='u_zhang',project='proj_jia',source_id=None,content=None,**changes):
        body=dict(project=project,topic=self.title,source_id=source_id or self.sid,source_name='霜桥说明',
                  source_type='project_plan',knowledge_type='rule',content=content or self.title+'为731万元。',generated_at=self.generated)
        body.update(changes)
        return self.post('upload',user,**body)

    def activate(self,kid,user='u_zhang',active=True,replace_id=''):
        return self.client.patch('/api/knowledge/'+kid+'/activation',json=dict(active=active,replace_id=replace_id),headers={'X-User-Id':user})

    def release(self,space='space_jia',user='u_zhang'):
        d=self.client.post('/api/wiki/'+space+'/compile',headers={'X-User-Id':user})
        self.assertEqual(d.status_code,200,d.text)
        r=self.client.post('/api/wiki/'+space+'/publish',headers={'X-User-Id':user},json={'draft_id':d.json()['draft_id']})
        self.assertEqual(r.status_code,200,r.text)

    def test_schema_exact(self):
        tables={next(iter(r.values())) for r in query('SHOW TABLES')}
        self.assertEqual(tables,{'project_members','knowledge_contents','source_documents',
                                 'wiki_release_heads','wiki_revoked_sources','wiki_deleted_blocks',
                                 'wiki_operations','wiki_saved_answers','wiki_lint_decisions'})
        self.assertEqual({r['Field'] for r in query('SHOW COLUMNS FROM knowledge_contents')},
                         {'id','title','content','type','project_id','source_id','effective_from',
                          'start','end','section_path','updated_at','active','replaced_by'})
        self.assertEqual({r['Field'] for r in query('SHOW COLUMNS FROM source_documents')},
                         {'source_id','name','content','generated_at','source_type'})

    def test_generation_time_not_ingestion_time(self):
        r=self.upload();self.assertEqual(r.status_code,200,r.text)
        kid=r.json()['created'][0]
        row=query('SELECT k.updated_at,d.generated_at FROM knowledge_contents k JOIN source_documents d ON d.source_id=k.source_id WHERE k.id=%s',(kid,))[0]
        self.assertEqual(row['generated_at'],datetime(2024,3,10,9,30))
        self.assertEqual(row['updated_at'].date(),date.today())
        self.assertNotEqual(row['generated_at'].date(),row['updated_at'].date())

    def test_generation_time_required(self):
        body=dict(project='proj_jia',topic=self.title,source_name='说明',source_type='project_plan',content='完整正文')
        r=self.post('upload',**body);self.assertEqual(r.status_code,422)
        self.assertFalse(query('SELECT source_id FROM source_documents WHERE source_id=%s',(self.sid,)))

    def test_invalid_types_and_unknown_columns_rejected(self):
        self.assertEqual(self.upload(knowledge_type='任意类型').status_code,422)
        self.assertEqual(self.upload(source_type='任意来源').status_code,422)
        self.assertEqual(self.upload(active=True).status_code,422)
        self.assertEqual(self.upload(effective_date='2027-01-01').status_code,422)

    def test_member_submits_only_owner_can_activate(self):
        r=self.upload(user='u_wang');self.assertEqual(r.status_code,200,r.text)
        kid=r.json()['created'][0]
        self.assertNotIn(kid,{x['id'] for x in load_retrievable_items('u_wang')})
        self.assertEqual(self.activate(kid,'u_wang').status_code,403)
        self.assertEqual(self.activate(kid,'u_li').status_code,403)
        self.assertEqual(self.activate(kid).status_code,200)
        self.assertIn(kid,{x['id'] for x in load_retrievable_items('u_wang')})
        self.assertNotIn(kid,{x['id'] for x in load_retrievable_items('u_li')})

    def test_document_permission_and_original(self):
        raw='# 规则制度\n限额731万元。\n## 操作说明\n到工作台提交。'
        out=self.upload(content=raw).json()
        self.assertGreaterEqual(out['count'],2)
        docs=query('SELECT DISTINCT source_id FROM knowledge_contents WHERE id IN %s',(tuple(out['created']),))
        self.assertEqual([x['source_id'] for x in docs],[self.sid])
        ok=self.client.get('/api/documents/'+self.sid,headers={'X-User-Id':'u_wang'})
        self.assertEqual(ok.status_code,200);self.assertEqual(ok.json()['content'],raw)
        self.assertEqual(self.client.get('/api/documents/'+self.sid,headers={'X-User-Id':'u_li'}).status_code,404)
        self.assertEqual(self.client.get('/api/documents/'+self.sid).status_code,401)

    def test_duplicate_source_is_immutable_and_project_scoped(self):
        self.assertEqual(self.upload().status_code,200)
        self.assertTrue(self.upload().json()['duplicate'])
        self.assertEqual(self.upload(content='改过的文档正文').status_code,409)
        self.assertEqual(self.upload(user='u_li',project='proj_yi').status_code,409)
        self.assertEqual(len(query('SELECT source_id FROM source_documents WHERE source_id=%s',(self.sid,))),1)

    def test_edit_requires_reconfirmation_and_changes_update_time(self):
        kid=self.upload().json()['created'][0];self.activate(kid)
        # 已激活知识必须先取消激活才能编辑，不能靠编辑绕过发布边界。
        blocked=self.client.put('/api/knowledge/'+kid,json=dict(title=self.title,content=self.title+'为842万元。',type='rule'),headers={'X-User-Id':'u_zhang'})
        self.assertEqual(blocked.status_code,409,blocked.text)
        self.assertEqual(self.activate(kid,active=False).status_code,200)
        r=self.client.put('/api/knowledge/'+kid,json=dict(title=self.title,content=self.title+'为842万元。',type='rule'),headers={'X-User-Id':'u_zhang'})
        self.assertEqual(r.status_code,200,r.text)
        row=query('SELECT content,active,updated_at FROM knowledge_contents WHERE id=%s',(kid,))[0]
        self.assertFalse(row['active']);self.assertIn('842',row['content'])
        # 取消激活后该分块退出正式依据，编辑出的 842 不进入问答。
        self.assertNotIn(kid,{r['id'] for r in load_retrievable_items('u_wang')})
        # P0 引用一致性：旧来源只支撑 731，编辑出的 842 不得用它重新激活。
        bad=self.activate(kid)
        self.assertEqual(bad.status_code,409,bad.text)
        self.assertIn('原文',bad.text)
        self.assertNotIn(kid,{r['id'] for r in load_retrievable_items('u_wang')})
        # 正例：上传含 842 的新来源后，新候选可激活且锚点精确回指。
        new_source=self.sid+'-842'
        self.assertEqual(self.upload(source_id=new_source,content=self.title+'为842万元。').status_code,200)
        new_id=query('SELECT id FROM knowledge_contents WHERE source_id=%s',(new_source,))[0]['id']
        self.assertEqual(self.activate(new_id).status_code,200)
        fresh=query('SELECT k.`start`,k.`end`,d.content FROM knowledge_contents k '
                    'JOIN source_documents d ON d.source_id=k.source_id WHERE k.id=%s',(new_id,))[0]
        self.assertEqual(fresh['content'][fresh['start']:fresh['end']],self.title+'为842万元。')

    def test_legacy_anchor_checked_before_publication(self):
        from app.store.mysql_client import execute
        kid=self.upload().json()['created'][0]
        execute('UPDATE knowledge_contents SET `start`=NULL,`end`=NULL WHERE id=%s',(kid,))
        self.assertEqual(self.activate(kid).status_code,200)
        span=query('SELECT `start`,`end` FROM knowledge_contents WHERE id=%s',(kid,))[0]
        self.assertEqual((span['start'],span['end']),(0,len(self.title+'为731万元。')))
        execute('UPDATE knowledge_contents SET active=0,`start`=NULL,`end`=NULL,content=%s WHERE id=%s',('无原文支持的新金额',kid))
        self.assertEqual(self.activate(kid).status_code,409)
        self.assertIn('731',next(r['content'] for r in load_retrievable_items('u_wang') if r['id']==kid))

    def test_http_chat_allocates_distinct_trace_ids(self):
        with patch('app.agent.harness.control.ask',new_callable=AsyncMock,return_value={}) as ask:
            for _ in range(2):
                self.assertEqual(self.post('chat',question='甲项目预算？').status_code,200)
        ids=[call.kwargs['run_id'] for call in ask.await_args_list]
        self.assertEqual(len(set(ids)),2)

    def test_atomic_replace_and_deactivate(self):
        old=self.upload().json()['created'][0];self.activate(old)
        new=self.upload(source_id=self.sid+'-new',content=self.title+'为842万元。').json()['created'][0]
        self.assertEqual(self.activate(new,replace_id=old).status_code,200)
        rows={r['id']:r['active'] for r in query('SELECT id,active FROM knowledge_contents WHERE id IN %s',((old,new),))}
        self.assertFalse(rows[old]);self.assertTrue(rows[new])
        self.assertEqual(self.activate(new,active=False).status_code,200)
        self.assertNotIn(new,{x['id'] for x in load_retrievable_items('u_wang')})

    def test_invalid_replace_rolls_back(self):
        a=self.upload().json()['created'][0];self.activate(a)
        b=self.upload(source_id=self.sid+'-b',topic='不同标题').json()['created'][0]
        self.assertEqual(self.activate(b,replace_id=a).status_code,409)
        rows={r['id']:r['active'] for r in query('SELECT id,active FROM knowledge_contents WHERE id IN %s',((a,b),))}
        self.assertTrue(rows[a]);self.assertFalse(rows[b])

    def test_source_disable_and_wiki_graph(self):
        out=self.upload(content='## 规则制度\n限额731万元。\n## 操作说明\n打开工作台提交。').json()
        for kid in out['created']:self.activate(kid)
        self.release()
        headers={'X-User-Id':'u_wang'}
        graph=self.client.get('/api/wiki/space_jia/graph',params={'topic':self.title},headers=headers)
        self.assertEqual(graph.status_code,200,graph.text)
        self.assertTrue(graph.json()['nodes'])
        before=self.client.get('/api/wiki/space_jia',headers=headers);self.assertIn(out['created'][0],before.text)
        r=self.post('knowledge/withdraw',space_id='space_jia',source_id=self.sid)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['deactivated_knowledge'],len(out['created']))
        self.assertNotIn(out['created'][0],self.client.get('/api/wiki/space_jia',headers=headers).text)
        self.assertEqual(self.activate(out['created'][0]).status_code,409)
        self.assertTrue(query('SELECT source_id FROM source_documents WHERE source_id=%s',(self.sid,)))

    def test_withdrawn_id_not_reintroduced_by_stale_index(self):
        """P0 撤回一致性：撤回后 MySQL 白名单立即收缩，向量路拿不到旧 ID。"""
        kid=self.upload().json()['created'][0];self.activate(kid)
        # 撤回前：向量白名单（MySQL 当期可读集合）含该 ID
        from app.service.knowledge_db import load_retrievable_items
        self.release()
        before={x['id'] for x in load_retrievable_items('u_wang')}
        self.assertIn(kid,before)
        self.assertEqual(self.post('knowledge/withdraw',space_id='space_jia',source_id=self.sid).status_code,200)
        # 撤回后：即使索引层尚未刷新，宿主重读的授权白名单里已无此 ID
        after={x['id'] for x in load_retrievable_items('u_wang')}
        self.assertNotIn(kid,after)
        from app.agent.harness.tools.knowledge import knowledge_search_handler,KnowledgeSearchArgs
        out=knowledge_search_handler(KnowledgeSearchArgs(question=self.title,user_id='u_wang',
                                                         project='proj_jia',backend='keyword'))
        self.assertNotIn(kid,[c['item']['id'] for c in out['candidates']])

    def test_document_time_correction_is_owner_only(self):
        kid=self.upload().json()['created'][0]
        old=query('SELECT updated_at FROM knowledge_contents WHERE id=%s',(kid,))[0]['updated_at']
        body=dict(generated_at='2024-03-11T10:00:00+08:00')
        for user,expected in [('u_wang',403),('u_li',403),('u_zhang',200)]:
            r=self.client.patch('/api/documents/'+self.sid,json=body,headers={'X-User-Id':user});self.assertEqual(r.status_code,expected,r.text)
        self.assertEqual(query('SELECT updated_at FROM knowledge_contents WHERE id=%s',(kid,))[0]['updated_at'],old)
        self.assertEqual(query('SELECT generated_at FROM source_documents WHERE source_id=%s',(self.sid,))[0]['generated_at'],datetime(2024,3,11,10))

    def test_source_timezone_normalization_and_duplicates(self):
        self.assertEqual(self.upload(generated_at='2024-03-10T01:30:00Z').status_code,200)
        self.assertTrue(self.upload().json()['duplicate'])

    def test_unactivated_knowledge_is_not_a_withdrawn_document(self):
        kid=self.upload().json()['created'][0]
        r=self.client.get('/api/wiki/space_jia/impact',params={'source_id':self.sid},headers={'X-User-Id':'u_wang'})
        self.assertEqual(r.status_code,200,r.text)
        doc=r.json()['revisions'][0]
        self.assertNotIn('withdrawn',doc)
        self.assertEqual(doc['active_count'],0)
        self.assertFalse(doc['topics'][0]['active'])
        self.assertEqual(doc['topics'][0]['version_id'],kid)

    def test_historical_queries_rejected_and_metadata(self):
        past=(date.today()-timedelta(days=1)).isoformat()
        self.assertEqual(self.post('chat',question='甲项目限额',as_of_date=past).status_code,400)
        self.assertEqual(self.client.get('/api/wiki/space_jia',params={'as_of_date':past},headers={'X-User-Id':'u_wang'}).status_code,400)
        self.assertEqual(self.client.get('/api/wiki/space_jia',params={'history':1},headers={'X-User-Id':'u_wang'}).status_code,410)
        meta=self.client.get('/api/meta').json();self.assertEqual(len(meta['knowledge_types']),6);self.assertEqual(len(meta['source_types']),7);self.assertEqual(meta['source_types']['feedback'],'反馈');self.assertEqual(meta['knowledge_types']['feedback'],'反馈')

    def test_chat_uses_only_active_knowledge_with_document_reference(self):
        kid=self.upload().json()['created'][0]
        with patch('app.capability.llm.complete',new_callable=AsyncMock) as model:
            model.return_value=json.dumps({'类型':'回答','正文':self.title+'为731万元。 ['+kid+']','证据ID':[kid]},ensure_ascii=False)
            # 裁决与真实存储照常执行；成文模型的独立格式契约由现有测试覆盖。
            self.activate(kid)
            self.release()
            d=self.post('chat','u_wang',question='甲项目'+self.title+'是多少？').json()
        self.assertIn(kid,d['evidence_ids'],d)
        self.assertFalse(d['clarify_reason'],d)
        self.assertIn(kid,d['reply'])
        evidence=next(r for r in d['evidence'] if r['id']==kid)
        self.assertEqual(evidence['source_id'],self.sid)
        self.assertEqual(evidence['document_generated_at'],'2024-03-10 09:30:00')
        self.activate(kid,active=False)
        self.release()
        self.assertNotIn(kid,{x['id'] for x in load_retrievable_items('u_wang')})


    def test_selected_space_real_storage_isolation(self):
        # 同一标题、同一成员可读两个项目，切换空间必须只引用本项目。
        a=self.upload().json()['created'][0]
        b=self.upload(user='u_li',project='proj_yi',source_id=self.sid+'-yi',
                      content=self.title+'为956万元。').json()['created'][0]
        self.activate(a)
        self.activate(b,user='u_li')
        self.release();self.release('space_yi','u_li')
        for space, expected, other in [('space_jia',a,b),('space_yi',b,a)]:
            with patch('app.capability.llm.complete',new_callable=AsyncMock) as model:
                amount='731' if expected==a else '956'
                model.return_value=json.dumps({'类型':'回答','正文':self.title+'为'+amount+'万元。 ['+expected+']','证据ID':[expected]},ensure_ascii=False)
                response=self.post('chat','u_wang',space_id=space,question=self.title+'是多少？')
                self.assertEqual(response.status_code,200,response.text)
                d=response.json()
                self.assertIn(expected,d['evidence_ids'],d)
                self.assertNotIn(other,d['evidence_ids'],d)
                self.assertEqual(d['space_id'],space)
        # 双项目成员（u_wang 可读甲乙）的跨项目比较是合法能力：放行比较，
        # 但两侧事实仍各自受空间闸约束。单项目问题仍只引用本项目（上面两轮已验）。
        response=self.post('chat','u_wang',space_id='space_jia',question='甲和乙的项目预算分别是多少')
        self.assertNotEqual(response.json()['backend'],'clarify:space-scope')
        self.assertNotIn(self.sid+'-yi',response.json().get('evidence_ids',[]))
        response=self.post('chat','u_zhang',space_id='space_yi',question='预算是多少')
        self.assertEqual(response.status_code,403,response.text)


if __name__=='__main__':unittest.main()

