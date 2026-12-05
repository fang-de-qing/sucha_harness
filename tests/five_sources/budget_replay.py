"""同一业务日期、同八问：只改变预算版本，观察回答与引用。"""
import json
from datetime import date,timedelta
from contextlib import ExitStack,nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from fastapi.testclient import TestClient
from app.controller.server import app
from app.store.mysql_client import connect
from tests.five_sources.run import ROOT

def run():
    day=date.today()+timedelta(days=1)
    yesterday=(day-timedelta(days=1)).isoformat()
    tomorrow=(day+timedelta(days=1)).isoformat()
    tag=uuid4().hex
    with ExitStack() as st:
        conn=connect();st.callback(conn.close);st.callback(conn.rollback)
        for mod in ("app.store.mysql_client","app.service.knowledge_db","app.service.source_lifecycle"):
            st.enter_context(patch(mod+".mysql_conn",lambda *a,**k:nullcontext(conn)))
        folder=st.enter_context(TemporaryDirectory())
        st.enter_context(patch("app.service.knowledge_db.settings",SimpleNamespace(mysql=SimpleNamespace(snapshot_dir=Path(folder)))))
        c=st.enter_context(TestClient(app))
        def post(route,user,**body):
            r=c.post("/api/"+route,headers={"X-User-Id":user},json=body);r.raise_for_status();return r.json()
        def put(p,user,value):
            return post("upload",user,project=p,source_type="project_plan",source_id=tag+p,source_name="预算通知",topic="苍梧预算",knowledge_type="rule",content=f"苍梧预算为{value}万元。")["created"][0]
        def confirm(user,v,t,old=""):
            post("knowledge/confirm",user,version_id=v,effective_from=t,supersedes=old)
        a=put("proj_jia","u_zhang",140);confirm("u_zhang",a,yesterday)
        b=put("proj_jia","u_zhang",180);confirm("u_zhang",b,day.isoformat(),a)
        y=put("proj_yi","u_li",350);confirm("u_li",y,day.isoformat())
        n=put("proj_jia","u_zhang",260)
        q="甲项目苍梧预算是多少？"
        rows=[(q,"u_wang",tomorrow,b,n),("甲项目苍梧预算上限是多少？","u_zhang",tomorrow,b,n),
              (q,"u_wang",day.isoformat(),b,b),(q,"u_wang",yesterday,a,a),
              ("乙项目苍梧预算是多少？","u_wang",tomorrow,y,y),("乙项目苍梧预算是多少？","u_li",tomorrow,y,y),
              ("甲项目与乙项目的苍梧预算分别是多少？","u_wang",tomorrow,None,None),
              (q,"u_ghost",tomorrow,None,None)]
        output=[]
        for stage in (0,1):
            if stage:confirm("u_zhang",n,tomorrow,b)
            batch=[]
            for text,user,t,before,after in rows:
                d=post("chat",user,question=text,as_of_date=t)
                v=after if stage else before
                num={a:"140",b:"180",n:"260",y:"350"}.get(v)
                ok=(v in d["evidence_ids"] and v in d["reply"] and num in d["reply"] and not d["clarify_reason"]) if v else bool(d["clarify_reason"] and not d["evidence_ids"])
                batch.append({"身份":user,"问题":text,"日期":t,"回答":d["reply"],"通过":bool(ok),"预期证据":v})
            output.append(batch)
    target=ROOT.parents[1]/"runs"
    (target/"预算八问回放.json").write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf-8")
    lines=["# 预算 v2 → v3：同批八问","", "同一行的身份、问题、业务日期完全不变，只改变新版是否已确认。甲 v1=140、v2=180、v3=260；乙=350 万元。两次结果以真实接口返回为准。","", "| 身份／日期／问题 | v2（v3 待确认） | v3 已发布 | 两次断言 |","|---|---|---|---|"]
    for x,z in zip(*output):
        lines.append("|"+"|".join([x["身份"]+"／"+x["日期"]+"／"+x["问题"],x["回答"].replace("\n"," "),z["回答"].replace("\n"," "),"通过" if x["通过"] and z["通过"] else "未通过"])+"|")
    (target/"预算八问回放.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    return all(x["通过"] for b in output for x in b)
if __name__=="__main__":raise SystemExit(0 if run() else 1)

