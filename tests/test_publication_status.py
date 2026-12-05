"""经问答入口复核发布条件，不以模型自报状态放行。"""
import unittest
from contextlib import nullcontext
from unittest.mock import AsyncMock,patch
from app.agent.harness.control import ask

class Publication(unittest.IsolatedAsyncioTestCase):
    async def test_发布及降级(self):
        row=dict(id='E2',status='active',active=True)
        for verdict,missing,allowed,refs,backend,route in [
            ('pass',[],[row],['E2'],'模型(guard:refs)','answer'),
            ('pass',['审批'],[row],['E2'],'模型(guard:refs)','partial'),
            ('pass',[],[],['E2'],'模型(guard:refs)','clarify'),
            ('pass',[],[row],['外部'],'模型(guard:refs)','clarify'),
            ('pass',[],[row],[],'fallback:invalid-draft->evidence','evidence'),
            ('conflict',[],[row],[],'clarify:conflict-evidence','conflict')]:
            state=dict(reply='测试正文',verdict=verdict,sufficient=True,evidence=[row],validated_refs=refs,backend=backend,missing_aspects=missing)
            with patch('app.agent.harness.control.run_harness',new=AsyncMock(return_value=state)),patch('app.service.compiled_wiki.query_snapshot',return_value=nullcontext({})),patch('app.service.knowledge_db.load_retrievable_items',return_value=allowed),patch('app.service.trace_store.write_trace'):
                out=await ask('预算？',user_id='用户')
            self.assertEqual(out['publication_status']['route'],route)
            if route=='clarify':self.assertNotEqual(out['reply'],'测试正文')
