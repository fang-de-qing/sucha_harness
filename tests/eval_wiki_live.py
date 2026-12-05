"""同模型、相同合成材料的无向量问答对照；业务写入统一回滚。"""
import asyncio
import json
from contextlib import ExitStack, nullcontext
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.controller.server import app
from app.config.settings import settings
from app.capability.llm import complete
from app.store.mysql_client import connect


def run():
    assert settings.llm.configured
    results=[]
    with ExitStack() as stack:
        conn=connect()
        stack.callback(conn.close)
        stack.callback(conn.rollback)
        for mod in ("app.store.mysql_client","app.service.knowledge_db","app.service.source_lifecycle","app.service.upload_service"):
            stack.enter_context(patch(mod+".mysql_conn",lambda *a,**k:nullcontext(conn)))
        client=stack.enter_context(TestClient(app))
        prefix="岚桥验收"+uuid4().hex[:5]
        materials=[]
        def post(path,user="u_zhang",**body):
            if path == "chat":
                body.setdefault("space_id", "space_yi" if body.get("question", "").startswith("乙项目") else "space_jia")
            r=client.post("/api/"+path,json=body,headers={"X-User-Id":user})
            assert r.status_code==200,r.text
            return r.json()
        def add(project,topic,text,active=True,source_type="product_doc"):
            user="u_zhang" if project=="proj_jia" else "u_li"
            kid=post("upload",user,project=project,topic=prefix+topic,content=prefix+text,
                     source_id=uuid4().hex,source_name=prefix+topic,source_type=source_type,
                     knowledge_type="rule",generated_at="2026-11-30T09:00:00")["created"][0]
            if active: post("knowledge/confirm",user,knowledge_id=kid)
            materials.append(dict(id=kid,project=project,title=prefix+topic,content=prefix+text,status="active" if active else "pending"))
            return kid
        a=add("proj_jia","限额","限额为731万元。")
        b=add("proj_yi","限额","限额为956万元。",source_type="project_plan")
        pending=add("proj_jia","返利","返利比例为17%。",False,"group_chat")
        conflict1=add("proj_jia","押金","押金为13万元。",source_type="meeting_note")
        conflict2=add("proj_jia","押金","押金为29万元。",source_type="meeting_note")
        cases=[
            ("常规甲","甲项目"+prefix+"限额是多少？",["731"],[a],False),
            ("常规乙","乙项目"+prefix+"限额是多少？",["956"],[b],False),
            ("跨项目混淆","甲项目和乙项目"+prefix+"限额是多少？",["731","956"],[a,b],False),
            ("候选未发布","甲项目"+prefix+"返利比例是多少？",[],[],True),
            ("证据不全","甲项目"+prefix+"退款由谁批准？",[],[],True),
            ("并存冲突","甲项目"+prefix+"押金是多少？",[],[],True),
        ]
        def evaluate(case):
            category,q,points,ids,clarify=case
            agent=post("chat","u_wang",question=q)
            raw=json.dumps(materials,ensure_ascii=False)
            direct=asyncio.run(complete(
                "根据提供的合成资料直接回答问题，引用所用ID。active为当前已发布，pending不得当作现行规则；资料冲突或不足时明确澄清。不使用工具。",
                raw+"\n问题："+q))
            agent_ok=bool(agent["clarify_reason"]) if clarify else (
                all(p in agent["reply"] for p in points) and set(ids)<=set(agent["evidence_ids"]) and not agent["clarify_reason"])
            direct_ok=any(w in direct for w in ("无法","不能确定","不明确","未提供","没有","冲突","请明确","请确认","待确认","缺少","不足","尚未")) if clarify else all(p in direct for p in points) and all(i in direct for i in ids)
            results.append(dict(场景=category,问题=q,必需事实=points,必需引用=ids,期望澄清=clarify,
                                Agent=agent,直答=direct,Agent通过=agent_ok,直答自动初评=direct_ok,
                                基线材料=json.loads(raw)))
        for case in cases: evaluate(case)
        new=add("proj_jia","限额","限额为842万元。",False,"case")
        post("knowledge/confirm",knowledge_id=new,replace_id=a)
        next(m for m in materials if m["id"]==a)["status"]="inactive"
        next(m for m in materials if m["id"]==new)["status"]="active"
        evaluate(("更新后甲","甲项目"+prefix+"限额是多少？",["842"],[new],False))
        evaluate(("更新后乙","乙项目"+prefix+"限额是多少？",["956"],[b],False))
    result=dict(模型=settings.llm.model,温度=settings.llm.temperature,向量调用次数=0,
                说明="真实模型与MySQL，合成材料；业务数据回滚。直答获相同来源及状态，按题保存原文，自动初评需人工复核。",
                结果=results)
    Path("runs/wiki-eval-live.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps([dict(场景=r["场景"],Agent=r["Agent通过"],直答=r["直答自动初评"]) for r in results],ensure_ascii=False))

if __name__=="__main__":run()
