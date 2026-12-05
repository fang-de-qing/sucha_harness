"""使用同一编译、投影、差异链路验证预算、规划与来源的边界。"""
import asyncio
import json
from pathlib import Path
from unittest import TestCase

from app.service.compiled_wiki import overlay
from app.service.wiki_manifest import prepare
from app.service.wiki_reader import changes
from scripts.migrate_active_wiki import quoted_pages


async def versions():
    def row(i, topic, content, src):
        return dict(id=i, topic=topic, content=content, space_id='演示',
                    source=src, source_id=src, source_type='project_plan', knowledge_type='progress',
                    updated_at='2026-12-02', document_generated_at='2026-12-01')
    rows = [row('预算原文','专项预算','# 范围\n- **仅限本期**','方案甲'),
            row('规划原文','设备更新规划','设备按计划更新。','方案甲')]
    additions = [row('证据甲','专项预算','专项预算用于设备更新规划。','批复甲'),
                 row('证据乙','专项预算','专项预算用于设备更新规划。','批复乙')]
    base = None
    out = []
    for selected in [rows, rows+additions, rows+additions[1:], rows]:
        release = await prepare('演示', selected, base, quoted_pages, Path('.'))
        book = overlay(dict(space='验收项目',as_of='2026-12-02'), release, selected)
        book['changes'] = changes(out[-1] if out else dict(pages=[],edges=[]), book)
        out.append(book)
        base = release
    return out


class ReaderTests(TestCase):
    def test_same_document_is_not_a_business_edge_and_deactivation_prunes(self):
        start, linked, partial, final = asyncio.run(versions())
        self.assertEqual(start['edges'], [])
        self.assertEqual(len(linked['edges']), 2)
        self.assertEqual({e['rel'] for e in linked['edges']}, {'用于'})
        self.assertEqual(partial['changes']['relations'][0]['remaining'], 1)
        self.assertEqual(partial['changes']['relations'][0]['lost'], 1)
        self.assertEqual(final['edges'], [])
        self.assertEqual(final['changes']['removed_edges'], 1)
        self.assertNotIn('批复乙', json.dumps(final, ensure_ascii=False))

    def test_negation_condition_and_question_do_not_make_edges(self):
        async def run():
            topics=['专项预算','设备更新规划']
            for line in ['专项预算不用于设备更新规划。','若批准，专项预算用于设备更新规划。',
                         '专项预算用于设备更新规划？','专项预算用于其他规划。']:
                rows=[dict(id=str(i), topic=t, space_id='演示',content=line if i==0 else '设备明细。')
                      for i,t in enumerate(topics)]
                book=await prepare('演示',rows,None,quoted_pages,Path('.'))
                self.assertFalse(any(p['links'] for p in book['pages']))
        asyncio.run(run())


if __name__ == '__main__':
    print(json.dumps(asyncio.run(versions()), ensure_ascii=True))
