"""离线验证三层 Wiki 清单，模型使用可控替身，不声称线上模型实测。"""
import tempfile
import unittest
from pathlib import Path
from app.service.wiki_manifest import prepare


class ManifestTests(unittest.IsolatedAsyncioTestCase):
    async def test_hundred_update_remove_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            async def compiler(space, rows, directory):
                calls.extend(r['id'] for r in rows)
                return dict(pages=[dict(title=r['topic'],claims=[dict(text=r['content'],
                    evidence_ids=[r['id']])],links=[]) for r in rows])
            rows=[dict(space_id='甲',id=str(i),topic='事项'+str(i),content='原文'+str(i)) for i in range(100)]
            async def build(rs,old=None):
                return await prepare('甲',rs,old,compiler,Path(tmp))
            first=await build(rows)
            self.assertEqual(len(first['coverage']),100)
            self.assertEqual(len(calls),100)
            rows[0]=dict(rows[0],content='修订')
            rows.pop()
            rows.append(dict(space_id='甲',id='新',topic='新主题',content='新增'))
            calls.clear()
            second=await build(rows,first)
            self.assertEqual(set(calls),{'0','新'})
            self.assertEqual(second['coverage']['0'],first['coverage']['0'])
            self.assertEqual(second['removed'],['99'])
            self.assertEqual(first['records']['0']['content'],'原文0')
            self.assertNotIn('99',second['coverage'])
            self.assertEqual(len(second['coverage']),100)
            calls.clear()
            third=await build(rows,second)
            self.assertFalse(calls)
            self.assertEqual(second['pages'],third['pages'])

    async def test_missing_evidence_is_error(self):
        async def empty(*args):
            return dict(pages=[])
        with self.assertRaisesRegex(ValueError,'未覆盖'):
            await prepare('甲',[dict(id='甲一',space_id='甲',content='内容')],None,empty,Path('.'))

    async def test_cross_batch_link_and_removed_target(self):
        from scripts.migrate_active_wiki import quoted_pages
        from app.service.compiled_wiki import overlay
        rows=[dict(space_id='甲',id=str(i),topic='事项'+str(i),source_id='同一手册',
                   knowledge_type='rule',content='独立规定。') for i in range(5)]
        rows[0]['content']='超过限额时，参见[[事项4]]。'
        first=await prepare('甲',rows,None,quoted_pages,Path('.'))
        graph=overlay({},first,rows)
        self.assertEqual(len(graph['edges']),1)
        edge=graph['edges'][0]
        self.assertEqual((edge['src'],edge['dst']),(first['coverage']['0'][0],first['coverage']['4'][0]))
        self.assertEqual((edge['quote'],edge['evidence_id']),(rows[0]['content'],'0'))
        second=await prepare('甲',rows[:-1],first,quoted_pages,Path('.'))
        self.assertEqual(overlay({},second,rows[:-1])['edges'],[])
        self.assertEqual(len(overlay({},first,rows)['edges']),1)
