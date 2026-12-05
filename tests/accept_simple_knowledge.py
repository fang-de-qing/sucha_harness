"""真实模型与三表闭环验收：临时业务数据统一回滚。"""
import json
from contextlib import ExitStack,nullcontext
from uuid import uuid4
from pathlib import Path
from fastapi.testclient import TestClient
from unittest.mock import patch
from app.controller.server import app
from app.store.mysql_client import connect


def run():
    report=[]
    with ExitStack() as stack:
        conn=connect();stack.callback(conn.close);stack.callback(conn.rollback)
        for module in ('app.store.mysql_client','app.service.knowledge_db','app.service.source_lifecycle','app.service.upload_service'):
            stack.enter_context(patch(module+'.mysql_conn',lambda *a,**kw:nullcontext(conn)))
        client=stack.enter_context(TestClient(app));sid=uuid4().hex;title='流萤试点限额'+sid[:5]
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
        new=put('proj_jia','u_zhang',842,sid+'new');activate(new,replace=a)
        d=ask('甲');proves(d,new,842);assert a not in d['evidence_ids'];report.append(dict(阶段='原子停旧启新',回答=d['reply'],后端=d['backend'],通过=True))
        d=ask('乙');proves(d,b,956);report.append(dict(阶段='乙项目不受甲更新影响',回答=d['reply'],后端=d['backend'],通过=True))
        post('knowledge/withdraw',space_id='space_jia',source_id=sid+'new');d=ask('甲');assert new not in d['evidence_ids'];report.append(dict(阶段='停用来源',回答=d['reply'],通过=True))
    result=dict(通过=len(report),总数=len(report),结果=report,说明='真实模型与 MySQL，业务数据已回滚')
    Path('runs/simple-knowledge-live.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':run()
