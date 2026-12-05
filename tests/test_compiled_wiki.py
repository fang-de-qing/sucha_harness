"""发布层单测：未发布、修订不匹配、请求内固定版本。"""
import unittest
from unittest.mock import patch
from app.service import compiled_wiki as w
from tests.support.wiki_release import manifest


class CompiledWikiTests(unittest.TestCase):
    def test_request_pins_only_version_not_authorization(self):
        with patch.object(w,'resolve_space',return_value=({},'甲')),patch.object(w,'authorize') as auth,patch.object(w.store,'head',side_effect=['版本一','版本二']),patch.object(w,'read',side_effect=lambda s,v:v):
            with w.query_snapshot():
                self.assertEqual(w.published('成员','甲'),'版本一')
                self.assertEqual(w.published('成员','甲'),'版本一')
            self.assertEqual(w.published('成员','甲'),'版本二')
            self.assertEqual(auth.call_count,3)

    def test_unpublished_never_falls_back(self):
        res=w.overlay(dict(pages=[{'title':'未发布'}],edges=[]),None,[])
        self.assertEqual(res['pages'],[])
        self.assertIsNone(res['release_id'])

    def test_mismatched_revision_not_rendered(self):
        row=dict(id='V-a',source_id='来源',knowledge_type='rule',space_id='甲',topic='限额',content='731')
        release=manifest([row],'甲')
        result=w.overlay({},release,[row])
        self.assertEqual(result['pages'][0]['current'],[row])
        self.assertEqual(w.overlay({},release,[dict(row,content='842')])['pages'],[])
