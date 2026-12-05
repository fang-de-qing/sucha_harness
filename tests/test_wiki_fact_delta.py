"""验证迁移首更、热点多证据剪枝、缓存失效及长差分链。"""
import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock,patch
from app.service.wiki_manifest import prepare
from app.service.wiki_delta import encode,decode,INTERVAL
from app.service import llm_wiki_compiler as compiler
from scripts.migrate_active_wiki import quoted_pages


class FactDeltaTests(IsolatedAsyncioTestCase):
    async def test_legacy_hot_page_removal_and_multi_source_claim(self):
        rs=[dict(id=str(i),space_id='甲',topic='同主题',content='相同原文') for i in range(100)]
        base=await prepare('甲',rs,None,quoted_pages,Path('.'))
        base['origin']='旧系统已激活原文基线'
        p=base['pages'][0]
        p['claims']=[dict(text='相同原文',evidence_ids=[r['id'] for r in rs])]
        never=AsyncMock(side_effect=AssertionError('移除不应调用模型'))
        after=await prepare('甲',rs[1:],base,never,Path('.'))
        never.assert_not_awaited()
        self.assertEqual(len(after['pages'][0]['claims'][0]['evidence_ids']),99)
        self.assertNotIn('0',after['coverage'])
        self.assertEqual(len(p['claims'][0]['evidence_ids']),100)
        calls=[]
        async def count(s,rows,d):
            calls.extend(r['id'] for r in rows)
            return await quoted_pages(s,rows,d)
        await prepare('甲',rs+[dict(rs[0],id='新增')],base,count,Path('.'))
        self.assertEqual(calls,['新增'])

    async def test_cache_uses_actual_semantic_input_and_validates_cached_quote(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)/'空间'/'jobs'/'批次'/'0'
            r=dict(space_id='甲',active=True,topic='限额',id='A',content='预算731万元',updated_at='昨天')
            async def reply(prompt,body):
                line=json.loads(body)[0]['content']
                return json.dumps(dict(pages=[dict(title='预算',claims=[dict(text=line,evidence_ids=['A'])],links=[])]),ensure_ascii=False)
            model=AsyncMock(side_effect=reply)
            with patch.object(compiler,'complete',model):
                await compiler.compile_book('甲',[r],d)
                second=await compiler.compile_book('甲',[dict(r,updated_at='今天')],d)
                self.assertEqual(second['compile_cost']['cache_hits'],1)
                changed=await compiler.compile_book('甲',[dict(r,content='预算842万元')],d)
                self.assertEqual(changed['pages'][0]['claims'][0]['text'],'预算842万元')
                self.assertEqual(model.await_count,2)
                for path in (d.parents[2]/'fact-cache').glob('*.json'):
                    path.write_text('{}',encoding='utf-8')
                await compiler.compile_book('甲',[r],d)
                self.assertEqual(model.await_count,3)

    async def test_checkpoint_and_integrity(self):
        rows=[dict(id=str(i),space_id='甲',topic='预算',content='第'+str(i)+'条') for i in range(100)]
        base=await prepare('甲',rows,None,quoted_pages,Path('.'))
        for i in range(1,INTERVAL+2):
            new=dict(base,parent=base['draft_id'],draft_id=str(i),status='版'+str(i))
            new.pop('_delta_depth',None)
            patchdata=encode(base,new)
            if i==INTERVAL:
                self.assertNotIn('format',patchdata);self.assertEqual(patchdata['_delta_depth'],0);base=patchdata
            else:
                self.assertEqual(patchdata['format'],'wiki-delta-1')
                with self.assertRaises(ValueError):decode(base,dict(patchdata,checksum='坏'))
                rebuilt=decode(base,patchdata)
                self.assertEqual({k:v for k,v in rebuilt.items() if k!='_delta_depth'},new)
                base=rebuilt
