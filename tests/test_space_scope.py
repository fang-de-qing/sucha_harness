"""空间边界：选择范围必须锁定，其他项目与追问均不能覆盖。"""
import asyncio
import unittest
from unittest.mock import patch, AsyncMock, PropertyMock
from app.agent.harness import control
from app.config.settings import settings
from app.service.member_service import ApiError


class SpaceScopeTests(unittest.TestCase):
    def test_unauthorized_space(self):
        with patch('app.service.space_service.list_spaces_for_user', return_value=[]):
            with self.assertRaises(ApiError) as caught:
                asyncio.run(control.ask('预算是多少', user_id='u', space_id='other'))
            self.assertEqual(caught.exception.status, 403)

    def run_scoped(self, question, project='proj_jia'):
        registry=[('甲项目','proj_jia'),('乙项目','proj_yi'),('甲','proj_jia'),('乙','proj_yi')]
        def triage(state):
            state.update(asked_project='unknown',scenario='normal',source='mysql')
        async def execute(state):
            state.update(tool_results=[], rounds=1)
        def verify(state):
            state.update(evidence=[],sufficient=True,missing_aspects=[])
            return {'sufficient':True}
        async def answer(state):
            state.update(reply='测试回答',backend='test')
        with patch.object(control,'triage_step',side_effect=triage), patch(
            'app.agent.workflow.triage._known_projects_mysql',return_value=[]), patch(
            'app.agent.harness.intent.build_alias_registry',return_value=registry), patch.object(
            control,'rule_plan',return_value=[]) as plan, patch.object(
            control,'execute_step',side_effect=execute), patch.object(
            control,'verify_step',side_effect=verify), patch.object(
            control,'answer_step',side_effect=answer):
            state=asyncio.run(control.run_harness('scope-test',question,user_id='u',
                scope_project=project,space_id='space-test'))
            return state,plan.call_args

    def test_unqualified_question_uses_selected_project(self):
        for project in ['proj_jia','proj_yi']:
            state,call=self.run_scoped('预算是多少',project)
            self.assertEqual(state['asked_project'],project)
            self.assertEqual(call.args[1],project)
            self.assertEqual(state['space_id'],'space-test')

    def test_foreign_and_cross_project_never_search(self):
        for question in ['乙项目预算是多少','甲和乙的项目预算分别是多少','那乙呢','请问乙的预算是多少']:
            state,call=self.run_scoped(question)
            self.assertIsNone(call)
            self.assertEqual(state['backend'],'clarify:space-scope')
            self.assertEqual(state['evidence'],[])

    def test_endpoint_requires_and_forwards_space(self):
        from app.controller.server import chat,ChatDTO
        from fastapi import HTTPException
        with patch('app.controller.server._identity',return_value='u'), patch.object(
            type(settings.mysql),'configured',new_callable=PropertyMock,return_value=True), patch.object(
            control,'ask',new_callable=AsyncMock,return_value={'reply':'测试'}) as ask:
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(chat(ChatDTO(question='预算是多少'),'u'))
            self.assertEqual(caught.exception.status_code,400)
            asyncio.run(chat(ChatDTO(question='预算是多少',space_id='space_jia'),'u'))
            self.assertEqual(ask.call_args.kwargs['space_id'],'space_jia')
