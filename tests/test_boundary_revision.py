"""不会修改演示数据的边界回归。"""
import asyncio,json,os,subprocess,sys,unittest
from app.agent.workflow.verify import evaluate_evidence
from app.agent.workflow.triage import detect_project
from app.agent.harness.control import ask

class Boundaries(unittest.TestCase):
    def test_two_projects(self):
        aliases=[("甲项目","甲项目"),("乙项目","乙项目")]
        q="甲项目和乙项目分别要求提前几天？"
        for a in (aliases,aliases[::-1]):
            self.assertEqual(detect_project(q,a),"unknown")
        out=asyncio.run(ask(q,user_id="u_wang"))
        self.assertFalse(out['evidence_ids'])
        self.assertTrue(out['clarify_reason'])

    def test_mixed_evidence(self):
        items=[dict(id=str(i),topic=t,content=c,status="active",knowledge_type=k)
               for i,(k,t,c) in enumerate([("lesson","提审制度","上次提前七天"),
                         ("progress","提审进展","正在联调"),("rule","食堂制度","禁止浪费")])]
        self.assertFalse(evaluate_evidence("提审制度规定提前多少天？",items,"normal","proj_jia")["sufficient"])

    def test_mcp(self):
        calls=[("initialize",{}),("notifications/initialized",{}),("tools/list",{}),
               ("tools/call",{"name":"knowledge_search","arguments":{"question":"甲项目预算","user_id":"别人"}}),
               ("tools/call",{"name":"knowledge_update","arguments":{"project_id":"proj_jia","source_id":"验收",
               "source_name":"验收","source_type":"project_plan","generated_at":"2026-11-20T10:00:00","topic":"测试","content":"测试"}})]
        requests=[dict(jsonrpc="2.0",method=m,params=p,**({} if i==1 else {"id":i})) for i,(m,p) in enumerate(calls)]
        proc=subprocess.run([sys.executable,"-m","app.controller.mcp_stdio"],input="".join(json.dumps(r)+"\n" for r in requests),
                            capture_output=True,text=True,timeout=30,check=True,env={**os.environ,"MCP_USER_ID":"u_ghost"})
        init,listing,invalid,denied=[json.loads(s) for s in proc.stdout.splitlines()]
        self.assertEqual(init["result"]["protocolVersion"],"2025-06-18")
        self.assertEqual(len(listing["result"]["tools"]),2)
        self.assertEqual(invalid["error"]["code"],-32602)
        self.assertTrue(denied["result"]["isError"])

    def test_document_and_knowledge_failure_rolls_back(self):
        from unittest.mock import patch
        from uuid import uuid4
        from app.service.upload_service import upload_material
        from app.store.mysql_client import query
        ident=uuid4().hex
        with patch("app.service.upload_service.candidate_kind",side_effect=RuntimeError("模拟切片入库失败")):
            with self.assertRaisesRegex(RuntimeError,"模拟切片入库失败"):
                upload_material(operator_id="u_zhang",project_id="proj_jia",topic=ident,source_type="project_plan",
                                source_id=ident,source_name="回滚测试",content="本候选不能残留。",generated_at="2026-11-20T10:00:00")
        self.assertFalse(query("SELECT id FROM knowledge_contents WHERE title=%s",(ident,)))
        self.assertFalse(query("SELECT source_id FROM source_documents WHERE source_id=%s",(ident,)))
