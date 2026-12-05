"""Wiki 空间与图谱弱关系专项回归。"""
import unittest
from unittest.mock import patch
from app.service import wiki_knowledge as wiki

from tests.support.wiki_release import released

class WikiGraphFix(unittest.TestCase):
    def rows(self):
        return [dict(id=str(i),project='proj_bing',space_id='space_bing',scope='project_specific',
            status='active',topic='丙项目历史案例第%04d号'%i,knowledge_type='lesson',content='独立案例',
            effective_date='',source_revision_id='source-'+str(i),tags=[]) for i in range(10)]

    def test_template_titles_do_not_connect(self):
        rows=self.rows()
        public=dict(rows[0],id='public',project='general',space_id='space_team_public',scope='general',topic='甲项目投放复盘')
        with patch.object(wiki,'list_spaces_for_user',return_value=[dict(space_id='space_bing',project_id='proj_bing',name='丙项目空间')]),released(rows+[public]):
            book=wiki.build_pages('u','space_bing',include_inactive=False)
        self.assertEqual(len(book['pages']),10)
        self.assertEqual(book['edges'],[])
        self.assertNotIn('public',str(book))

    def test_explicit_reference_survives(self):
        rows=self.rows()[:2]
        rows[0]['content']='参见[['+rows[1]['topic']+']]'
        with patch.object(wiki,'list_spaces_for_user',return_value=[dict(space_id='space_bing',project_id='proj_bing',name='丙项目空间')]),released(rows):
            book=wiki.build_pages('u','space_bing',include_inactive=False)
        self.assertEqual(len(book['edges']),1)
        self.assertEqual('原文引用',book['edges'][0]['rel'])
    def test_inactive_visible_but_not_retrieved(self):
        row=self.rows()[0]
        candidate=dict(id='pending',title='待审预算',content='预算999万元',knowledge_type='rule',source_id='pending-source',source_locator='候选通知',source_type='project_plan',generated_at='',updated_at='')
        with patch.object(wiki,'list_spaces_for_user',return_value=[dict(space_id='space_bing',project_id='proj_bing',name='丙项目空间')]),released([row]),patch('app.service.knowledge_db.list_review_items',return_value={'candidates':[candidate]}):
            book=wiki.build_pages('u','space_bing')
            self.assertNotIn('待审预算',[p['title'] for p in book['pages']])
            self.assertNotIn('待审预算',[n['label'] for n in wiki.knowledge_graph(book)['nodes']])
            result=wiki.search_pages('u','proj_bing','待审预算','2026-12-01')
            self.assertNotIn('pending',[c['item']['id'] for c in result['candidates']])
