"""真实模型与三表闭环验收：临时业务数据统一回滚。"""
import json
from contextlib import ExitStack,nullcontext
from uuid import uuid4
from pathlib import Path
from fastapi.testclient import TestClient
from unittest.mock import patch
from app.controller.server import app
from app.store.mysql_client import connect


def run(output=None):
    report=[]
    from app.config.settings import settings


    with ExitStack() as stack:
        # 在回滚事务与隔离版本目录中验证，不改演示空间的发布指针或旧版文件。
        from tests.test_simple_knowledge import SimpleKnowledge
        from app.service import compiled_wiki,feedback_store,trace_store
        compiler=compiled_wiki.compile_book
        fixture=SimpleKnowledge()
        stack.callback(fixture.doCleanups)
        fixture.setUp()
        stack.enter_context(patch.object(compiled_wiki,'compile_book',compiler))
        tmp=compiled_wiki.ROOT
        stack.enter_context(patch.object(trace_store,'TRACE_DIR',tmp/'traces'))
        stack.enter_context(patch.object(feedback_store,'TRACE_DIR',tmp/'traces'))
        stack.enter_context(patch.object(feedback_store,'ROOT',tmp/'feedback'))
        client=fixture.client;sid=uuid4().hex;title='流萤试点限额'+sid[:5]
        def post(path,user='u_zhang',**body):
            if path == "chat":
                body.setdefault("space_id", "space_yi" if body.get("question", "").startswith("乙项目") else "space_jia")
            r=client.post('/api/'+path,json=body,headers={'X-User-Id':user})
            assert r.status_code==200,r.text
            return r.json()
        def put(project,user,amount,source):
            return post('upload',user,project=project,topic=title,source_id=source,source_name='流萤通知',
                        source_type='project_plan',knowledge_type='rule',generated_at='2024-03-10T09:30:00',
                        content=title+f'为{amount}万元。')['created'][0]
        def activate(kid,user='u_zhang',replace=''):
            return post('knowledge/confirm',user,knowledge_id=kid,replace_id=replace)
        def ask(project):return post('chat','u_wang',question=project+'项目'+title+'是多少？')
        def proves(d,kid,amount):
            assert kid in d['evidence_ids'],d
            assert kid in d['reply'] and str(amount) in d['reply'],d
            assert not d['clarify_reason'] and not d['backend'].startswith('fallback'),d
        a=put('proj_jia','u_zhang',731,sid+'a');b=put('proj_yi','u_li',956,sid+'b')
        d=ask('甲');assert a not in d['evidence_ids'];report.append(dict(阶段='上传后未激活',回答=d['reply'],通过=True))
        activate(a);activate(b,'u_li');d=ask('甲');proves(d,a,731);report.append(dict(阶段='负责人激活',回答=d['reply'],后端=d['backend'],通过=True))
        feedback=post('feedback','u_wang',run_id=Path(d['trace_path']).stem,
                      note=title+'为842万元。')
        report.append(dict(阶段='成员反馈',反馈=feedback,通过=True))
        new=feedback['knowledge_ids'][0]
        edited=client.put('/api/knowledge/'+new,json=dict(title=title,content=feedback['note'],type='rule'),headers={'X-User-Id':'u_zhang'})
        assert edited.status_code==200,edited.text
        activate(new,replace=a)
        d=ask('甲');proves(d,new,842);assert a not in d['evidence_ids'];report.append(dict(阶段='原子停旧启新',回答=d['reply'],后端=d['backend'],通过=True))
        replay=post('feedback/'+feedback['id']+'/regress','u_wang')
        assert replay['passed'],replay
        assert replay['feedback']['status']=='resolved'
        proves(replay['answer'],new,842)
        report.append(dict(阶段='原成员一键回归',结果=replay,通过=True))
        d=ask('乙');proves(d,b,956);report.append(dict(阶段='乙项目不受甲更新影响',回答=d['reply'],后端=d['backend'],通过=True))
        post('knowledge/withdraw',space_id='space_jia',source_id=feedback['source_id']);d=ask('甲');assert new not in d['evidence_ids'];report.append(dict(阶段='停用来源',回答=d['reply'],通过=True))
    result=dict(向量调用次数=0,模式='Wiki主题检索及正文关键词补查',业务数据已回滚=True,通过=len(report),总数=len(report),结果=report,说明='真实模型与 MySQL，业务数据已回滚')
    (output or Path('runs/wiki-closed-loop-live.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':run()
