"""迁移已审核的旧版主题，仅当原版指纹与权威 RS 完全一致时允许切换。"""
import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.service import compiled_wiki as wiki
from app.service.wiki_manifest import digest, dependencies, prepare


async def migrate(space, apply=False):
    legacy=json.loads((wiki.folder(space)/'published.json').read_text(encoding='utf-8'))
    if legacy.get('space_id')!=space or legacy.get('status')!='已发布':
        raise ValueError('不是本空间的已审核产物')
    user=legacy['published_by']
    rows=wiki.snapshot(user,space)
    old_rows=[{k:v for k,v in r.items() if k not in ('start','end','section_path')} for r in rows]
    fingerprint=hashlib.sha256(json.dumps(old_rows,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    if fingerprint!=legacy['fingerprint']:
        raise ValueError('旧版本已失效，需重新编译并审核')
    if wiki.store.head(space):
        raise ValueError('空间已有新版发布指针，不覆盖')
    records={r['id']:r for r in rows}
    pages=[dict(p,id='topic-'+digest([space,p['title']])[:24],
                aliases=sorted({records[i]['topic'] for i in dependencies(p)})) for p in legacy['pages']]
    async def never(*args):
        raise AssertionError('迁移不得生成新结论')
    result=await prepare(space,rows,dict(pages=pages,revisions={i:digest(r) for i,r in records.items()}),
                         never,wiki.folder(space))
    result.update(fingerprint=digest(rows),migrated_from=legacy['draft_id'])
    if apply:
        wiki.save(wiki.folder(space)/'drafts'/(result['draft_id']+'.json'),result)
        wiki.publish(user,space,result['draft_id'])
    print(json.dumps(dict(空间=space,主题数=len(pages),覆盖分块=len(result['coverage']),
                     已切换=apply,发布编号=result['draft_id'] if apply else None),ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('space')
    parser.add_argument('--apply',action='store_true',help='校验后切换版本')
    args=parser.parse_args()
    asyncio.run(migrate(args.space,args.apply))
