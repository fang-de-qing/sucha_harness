"""主题页、问答接线、派生整理稿与知识网络边界测试。"""
import asyncio
import json
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, AsyncMock
from app.service import wiki_knowledge as wiki
from app.service.member_service import ApiError


def item(vid='V-one', **changes):
    row = dict(id=vid, project='proj_jia', scope='project_specific', topic='预算',
               content='预算为180万元。', version='v1', status='active',
               effective_date='2026-11-01', effective_to='', source='通知#[0,12)',
               source_revision_id='rev-one', source_type='project_plan', tags=[],
               space_id='space_jia', knowledge_type='rule', applicability_type='single_project',
               applicable_project_id='proj_jia', supersedes='')
    row.update(changes)
    return row


from tests.support.wiki_release import released

class WikiKnowledgeTests(TestCase):
    def setUp(self):
        spaces = patch.object(wiki, 'list_spaces_for_user', return_value=[dict(space_id='space_jia', project_id='proj_jia', name='甲项目')])
        spaces.start();self.addCleanup(spaces.stop)
        rows = released([item()])
        self.loader=self.enterContext(rows)

    def book(self):
        return wiki.build_pages('reader', 'space_jia', date(2026,11,30), include_inactive=False)

    def test_permission_denied_before_read(self):
        with self.assertRaises(ApiError):
            wiki.build_pages('reader','space_yi')
        self.loader.assert_not_called()

    def test_no_identity_rejected(self):
        with self.assertRaises(ApiError):
            wiki.build_pages('', 'space_jia')

    def test_current_activation_not_legacy_dates(self):
        self.loader.return_value=[item(),item('V-new',effective_date='2099-12-01',content='预算260万元。')]
        page=self.book()['pages'][0]
        self.assertEqual(len(page['current']),2)
        self.assertEqual(page['future'],[])
        self.assertEqual(page['history'],[])
        self.assertTrue(page['conflict'])
        with self.assertRaises(ApiError):
            wiki.build_pages('reader','space_jia',history=True)

    def test_applicability_and_other_project_excluded(self):
        self.loader.return_value=[item(),item('V-other',project='proj_yi',space_id='space_yi'),item('V-public',project='general',scope='general',applicable_project_id='proj_yi')]
        self.assertEqual([r['id'] for p in self.book()['pages'] for r in p['evidence']],['V-one'])

    def test_shared_source_and_links(self):
        self.loader.return_value=[item(content='预算180万元，参见[[审批]]。'),item('V-two',topic='审批',content='总监审批。')]
        graph=wiki.knowledge_graph(self.book())
        self.assertEqual(len(graph['nodes']),2)
        self.assertNotIn('共享来源',graph['edges'][0]['rel'])
        self.assertEqual('原文引用',graph['edges'][0]['rel'])
        ids={n['id'] for n in graph['nodes']}
        self.assertTrue(all(e['src'] in ids and e['dst'] in ids for e in graph['edges']))

    def test_graph_limit_no_dangling_edges(self):
        self.loader.return_value=[item(),item('V-two',topic='审批')]
        graph=wiki.knowledge_graph(self.book(),limit=1)
        self.assertTrue(graph['truncated']);self.assertEqual(graph['edges'],[])

    def test_navigation_current_evidence_and_budget(self):
        self.loader.return_value=[item(),item('V-new',effective_date='2026-12-01',content='预算260万元。')]
        result=wiki.search_pages('reader','proj_jia','预算是多少','2026-11-30')
        self.assertEqual(result['backend'],'wiki')
        self.assertEqual({c['item']['id'] for c in result['candidates']},{'V-one','V-new'})
        self.loader.return_value=[item(content='很长'*13000)]
        result=wiki.search_pages('reader','proj_jia','预算是多少','2026-11-30')
        self.assertEqual(result['candidates'],[]);self.assertTrue(result['truncated'])

    def test_removed_source_disappears_without_rebuild(self):
        pid=self.book()['pages'][0]['id'];self.loader.return_value=[]
        self.assertEqual(self.book()['pages'],[])
        with self.assertRaises(ApiError):
            asyncio.run(wiki.synthesize_page('reader','space_jia',pid,date(2026,11,30)))

    def test_navigation_covers_distinct_facets_not_similar_noise(self):
        self.loader.return_value=[
            item(topic='星港普通活动提审期限',content='普通活动提前3天提审。',source_revision_id='rev-rule'),
            item('V-pilot',topic='星港试点提审期限',content='试点提前2天提审。',source_revision_id='rev-pilot'),
            item('V-op',topic='星港后台提交窗口',content='后台在提前2天仍可提交，不校验项目排期。',knowledge_type='operation',source_revision_id='rev-op'),
            item('V-history',topic='星港普通活动提审期限复盘',content='上次提前1天。',knowledge_type='lesson',source_revision_id='rev-history')]
        result=wiki.search_pages('reader','proj_jia','星港普通活动提审期限是几天','2026-11-30')
        self.assertEqual([c['item']['id'] for c in result['candidates']],['V-one'])
        result=wiki.search_pages('reader','proj_jia','后台提前2天可提交，普通活动提审期限也变了吗','2026-11-30')
        self.assertEqual({c['item']['id'] for c in result['candidates']},{'V-one','V-op'})

    def test_question_dates_do_not_create_future_versions(self):
        from app.agent.workflow.verify import has_conflict
        self.loader.return_value=[item(effective_to='2026-12-01'),item('V-new',effective_date='2026-12-01',content='预算260万元。')]
        result=wiki.search_pages('reader','proj_jia','当前和12月1日起预算分别多少','2026-11-30')
        rows=[c['item'] for c in result['candidates']]
        self.assertEqual([r['wiki_phase'] for r in rows],['current','current'])
        self.assertTrue(has_conflict(rows))
        self.assertTrue(has_conflict(rows + [dict(rows[1], id='V-overlap', effective_date='2026-12-02', content='重叠未来规则999万元。')]))
        result=wiki.search_pages('reader','proj_jia','当前预算多少','2026-11-30')
        self.assertEqual({c['item']['id'] for c in result['candidates']},{'V-one','V-new'})

    def test_public_space_search_uses_general_mapping(self):
        """公共空间 project_id=None，问答层必须按 general 命中同一空间。"""
        book = self.book()
        public = [dict(space_id='space_team_public', project_id=None, name='团队公共空间')]
        with patch.object(wiki, 'list_spaces_for_user', return_value=public), \
             patch.object(wiki, 'build_pages', return_value=book):
            result = wiki.search_pages('reader', 'general', '预算是多少', '2026-11-30')
        self.assertEqual(result['backend'], 'wiki')
        self.assertEqual([c['item']['id'] for c in result['candidates']], ['V-one'])

    def test_hot_topic_not_zero_recall_under_budget(self):
        """P0 回归：同主题多条超总预算时，按证据粒度装入，相关条目进前列且留舍弃痕迹。"""
        filler='常规说明'+'文字'*998            # 每条约 2000 字
        target='目标限额为842万元。'+'背景'*995  # 唯一含目标值的证据
        self.loader.return_value=[item('V-%02d'%i, content=target if i==12 else filler) for i in range(13)]
        result=wiki.search_pages('reader','proj_jia','目标限额是多少','2026-11-30')
        ids=[c['item']['id'] for c in result['candidates']]
        self.assertIn('V-12',ids[:5], '最相关的目标证据应进前五，不能整页跳过')
        self.assertLessEqual(sum(len(c['item']['content']) for c in result['candidates']),24000)
        self.assertTrue(result['dropped'], '因预算舍弃的证据须留痕')
        self.assertTrue(result['truncated'])

    def test_synthesis_caches_and_invalidates(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(wiki,'CACHE_ROOT',Path(folder)), patch('app.capability.llm.complete',new_callable=AsyncMock) as model:
            model.return_value=json.dumps(dict(sections=[dict(title='当前结论',claims=[dict(text='预算180万元。',evidence_ids=['V-one'])])]))
            pid=self.book()['pages'][0]['id']
            first=asyncio.run(wiki.synthesize_page('reader','space_jia',pid,date(2026,11,30)))
            second=asyncio.run(wiki.synthesize_page('reader','space_jia',pid,date(2026,11,30)))
            self.assertEqual(first,second);self.assertEqual(model.await_count,1)
            self.loader.return_value=[item(content='更新后的预算180万元。')]
            third=asyncio.run(wiki.synthesize_page('reader','space_jia',pid,date(2026,11,30)))
            self.assertNotEqual(first['fingerprint'],third['fingerprint']);self.assertEqual(model.await_count,2)

    def test_invalid_citation_not_cached(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(wiki,'CACHE_ROOT',Path(folder)), patch('app.capability.llm.complete',new_callable=AsyncMock) as model:
            model.return_value=json.dumps(dict(sections=[dict(title='结论',claims=[dict(text='伪造',evidence_ids=['V-secret'])])]))
            with self.assertRaises(ApiError):
                asyncio.run(wiki.synthesize_page('reader','space_jia',self.book()['pages'][0]['id'],date(2026,11,30)))
            self.assertEqual(list(Path(folder).iterdir()),[])

    def test_withdraw_during_model_call(self):
        pid=self.book()['pages'][0]['id']
        async def model(*args):
            self.loader.return_value=[]
            return json.dumps(dict(sections=[dict(title='结论',claims=[dict(text='预算180万元',evidence_ids=['V-one'])])]))
        with patch('app.capability.llm.complete',side_effect=model):
            with self.assertRaises(ApiError):
                asyncio.run(wiki.synthesize_page('reader','space_jia',pid,date(2026,11,30)))

    def test_planner_and_aggregate_connected(self):
        from app.agent.harness.planner import rule_plan, replan_plan
        from app.agent.harness.control import _aggregate
        self.assertEqual(rule_plan('预算','proj_jia','normal','reader','2026-11-30')[0]['tool'],'wiki_search')
        plan=replan_plan('预算','proj_jia','reader','2026-11-30','wiki')
        self.assertEqual(plan[0]['tool'],'knowledge_search')
        evidence,_=_aggregate([dict(ok=True,name='wiki_search',data=dict(candidates=[dict(item=item())]))])
        self.assertEqual(evidence[0]['id'],'V-one')
