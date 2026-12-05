"""把旧系统已对外可查的原始主题原样冻结为首次发布基线，不生成或代审新业务知识。"""
import argparse
import asyncio
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.service import compiled_wiki as wiki
from app.service.wiki_manifest import prepare, digest
from app.store.mysql_client import query


async def quoted_pages(space, rows, directory):
    return dict(pages=[dict(title=r['topic'],claims=[dict(text=r['content'],evidence_ids=[r['id']])],
                            links=[]) for r in rows])


async def seed(space,apply):
    _,project=wiki.resolve_space(space_id=space)
    if wiki.store.head(space) or (wiki.folder(space)/'published.json').exists():
        raise ValueError('已有发布记录，不能用原始主题基线覆盖')
    owners=query("SELECT user_id FROM project_members WHERE project_id=%s AND role='owner' ORDER BY user_id",(project,))
    if not owners:raise ValueError('空间缺少负责人')
    owner=owners[0]['user_id']
    rows=wiki.snapshot(owner,space)
    base=await prepare(space,rows,None,quoted_pages,wiki.folder(space))
    base.update(fingerprint=digest(rows),origin='旧系统已激活原文基线：无新增结论，未调用模型')
    if apply:
        wiki.save(wiki.folder(space)/'drafts'/(base['draft_id']+'.json'),base)
        wiki.publish(owner,space,base['draft_id'])
    print(space,'原文分块',len(rows),'主题',len(base['pages']),'已切换' if apply else '仅核对')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('spaces',nargs='+')
    p.add_argument('--apply',action='store_true')
    args=p.parse_args()
    for space in args.spaces:asyncio.run(seed(space,args.apply))
