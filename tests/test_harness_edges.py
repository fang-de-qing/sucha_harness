"""验证文件完整性、等待任务作用域、显式提交及工具故障的边界。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.agent.harness.control import ask,answer_step
from app.service import session_store
from app.service.wiki_reader import markdown_view
from tests.support.wiki_release import released
from app.agent.harness.control import run_harness


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def test_澄清期间删除目标不会转答另一个预算(self):
        base=dict(space_id='甲空间',project='甲',status='active',knowledge_type='rule',
                  active=True,scope='project_specific',effective_date='',effective_to='',tags=[])
        rows=[dict(base,id=str(i),topic=t+'预算',content=t+'预算上限十元。',source=t,source_id=t)
              for i,t in enumerate(['差旅','培训'])]
        with tempfile.TemporaryDirectory() as tmp, released(rows) as loader,patch(
            'app.service.compiled_wiki.ROOT',Path(tmp)),patch('app.service.wiki_knowledge.list_spaces_for_user',
            return_value=[dict(space_id='甲空间',project_id='甲',name='甲项目')]),patch(
            'app.service.knowledge_db.load_retrievable_items',side_effect=lambda u,*args:loader()),patch(
            'app.agent.workflow.triage._known_projects_mysql',return_value=[('甲','甲项目')]):
            kwargs=dict(user_id='甲成员',session_id='删改回归',scope_project='甲',space_id='甲空间')
            from app.service.telemetry import measure
            with measure() as asking:
                first=await run_harness('一','预算上限是多少？',**kwargs)
            self.assertEqual(first.get('verdict'),'awaiting_selection')
            self.assertTrue(any(s['name']=='control.clarify' and s['option_count']==2 for s in asking['spans']))
            loader.return_value=rows[:1]
            with measure() as resuming:
                second=await run_harness('二','第二个',**kwargs)
            self.assertTrue(any(s['name']=='control.resume' and s['previous_run_id']=='一' for s in resuming['spans']))
            self.assertEqual(second.get('verdict'),'selection_unavailable')
            self.assertEqual(second['evidence'],[])

    async def test_成文超时与查询失败走不同出口(self):
        from app.agent.workflow.answer import answer_node
        with patch('app.agent.workflow.answer.complete',side_effect=TimeoutError):
            out=await answer_node(dict(question='上限？',sufficient=True,
                evidence=[dict(id='有效依据',content='上限十元。',source='办法')]))
        self.assertIn('有效依据',out['reply'])
        self.assertIn('上限十元',out['reply'])
        self.assertIn('fallback',out['backend'])

    def test_篡改页面不得进入回答(self):
        book=dict(pages=[dict(id='a',title='规则',claims=[dict(text='当前上限十元')],current=[])],edges=[])
        with tempfile.TemporaryDirectory() as tmp:
            markdown_view(book,Path(tmp),read_files=True)
            f=next(Path(tmp).rglob('*.md'))
            f.write_text('未经发布的金额',encoding='utf8')
            with self.assertRaises(ValueError):
                markdown_view(book,Path(tmp),read_files=True)

    async def test_复核器离线不是没有证据(self):
        s=dict(question='上限？',tool_results=[dict(ok=True,data=dict(filtered_out=[dict(reason='host_recheck_unavailable')]))])
        await answer_step(s)
        self.assertEqual(s['verdict'],'retrieval_unavailable')

    async def test_确认需同身份同空间同版本并真实取得回执(self):
        key=('confirm','用户','甲','对话')
        old=dict(space='甲',release='版本',ids=['依据'],run_id='r1')
        with patch('app.service.space_service.list_spaces_for_user',return_value=[dict(space_id='甲'),dict(space_id='乙')]),patch('app.service.space_service.resolve_space',return_value=('甲','项目')),patch('app.service.compiled_wiki.published',return_value=dict(draft_id='版本',records={'依据':{}})),patch('app.service.feedback_store.submit',return_value={'id':'回执'}) as submit:
            for user,space,version,expected in [('别人','甲','版本',False),('用户','乙','版本',False),('用户','甲','过期',False),('用户','甲','版本',True)]:
                session_store.exchange_prompt(key,dict(old,release=version))
                r=await ask('请负责人确认',user_id=user,session_id='对话',space_id=space)
                self.assertEqual(bool(r['confirmation_id']),expected)
            r=await ask('请负责人确认',user_id='用户',session_id='对话',space_id='甲')
            self.assertFalse(r['confirmation_id'])
            submit.assert_called_once()

    def test_待澄清不跨用户且只消费一次(self):
        prompt=dict(space='甲',question='预算多少',options=['设备','培训'])
        session_store.exchange_prompt('1:甲:测试',prompt)
        self.assertIsNone(session_store.exchange_prompt('1:乙:测试'))
        self.assertEqual(session_store.exchange_prompt('1:甲:测试'),prompt)
        self.assertIsNone(session_store.exchange_prompt('1:甲:测试'))
