"""Wiki 前端接线回归：保留现有视图，不加载已取消的历史控件。"""
from pathlib import Path
import re
import unittest

ROOT=Path(__file__).resolve().parents[1]

class FrontendContract(unittest.TestCase):
    def test_wiki_has_one_loader_and_initializes_after_script(self):
        html=(ROOT/'web/wiki.html').read_text(encoding='utf-8')
        js=(ROOT/'web/wiki-explorer.js').read_text(encoding='utf-8')
        self.assertEqual(len(re.findall(r'async function load\(',html+js)),1)
        self.assertLess(html.index('src="/wiki-explorer.js"'),html.index('initWikiMeta().finally'))
        for removed in ["el('hist')","el('day')",'展开历史版本']:
            self.assertNotIn(removed,html+js)
        for retained in ['renderImpact','showGraph','renderNetwork','synthesize']:
            self.assertIn(retained,html+js)

    def test_chat_submits_current_space(self):
        html=(ROOT/'web/index.html').read_text(encoding='utf-8')
        self.assertIn('space_id:currentSpace().space_id',html)
        self.assertIn('一键回归原问题',html)
        self.assertNotIn('strategy:',html)
