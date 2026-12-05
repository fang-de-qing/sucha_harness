"""以固定草稿隔离测量成文出口，不把模拟耗时当成在线延迟。"""
import asyncio
import json
import time
import unittest
from unittest.mock import AsyncMock, patch, PropertyMock
from app.agent.workflow.answer import answer_node
from app.agent.workflow.final_prompt import SYSTEM
from app.config.settings import settings


class AnswerContract(unittest.TestCase):
    def run_answer(self, raw):
        rows=[dict(id="E2",content="本期培训预算上限为42万元。",source="预算表"),
              dict(id="P1",content="未激活候选为88万元。",source="草案",status="pending")]
        model=AsyncMock(return_value=raw)
        with patch.object(type(settings.llm),"configured",new_callable=PropertyMock,return_value=True), patch("app.agent.workflow.answer.complete",new=model):
            out=asyncio.run(answer_node(dict(sufficient=True,question="培训上限？",evidence=rows)))
        self.assertEqual(model.await_args.args[0],SYSTEM)
        self.assertNotIn("P1",model.await_args.args[1])
        self.assertEqual(model.await_args.args[1].count("本期培训预算上限为42万元。"),1)
        return out

    def test_草稿出口(self):
        source="本期培训预算上限为42万元。"
        def pack(body,refs=("E2",),kind="回答",ok=True):
            return json.dumps(dict(类型=kind,正文=body,证据ID=list(refs),answered=ok),ensure_ascii=False)
        good=[pack("你选的是培训预算，这期最多42万元。"),pack(source),pack("请补充审批依据。",(),"澄清",False)]
        bad=[pack(" "),pack("已提交负责人核对。"),pack("参见 [其他]。"),pack(source,()),pack(source,("E2","E2"))]
        bad.extend([pack(source,["P1"]),pack(source,["其他"]),pack("可能由总监批准。",(),"澄清",False),"非结构化回答"])
        for raw in good:
            self.assertNotIn("fallback",self.run_answer(raw)["backend"])
        for raw in bad:
            out=self.run_answer(raw)
            self.assertEqual(out["backend"],"fallback:invalid-draft->evidence")
            self.assertIn(source,out["reply"])
            self.assertNotIn("88万元",out["reply"])
            self.assertNotIn("财务总监",out["reply"])
