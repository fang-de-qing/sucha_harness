"""单元测试边界：注入固定已发布清单；不把项目 SQL 或线上模型混入检索测试。"""
from contextlib import contextmanager
import re
from unittest.mock import patch, Mock
from app.service.wiki_manifest import digest


def manifest(rows, space):
    records={};pages={}
    for original in rows:
        if original.get('space_id')!=space:continue
        r=dict(original);r.setdefault('source_id',r.get('source_revision_id','测试来源'))
        records[r['id']]=r
        p=pages.setdefault(r['topic'],dict(id=digest(r['topic']),title=r['topic'],aliases=[],claims=[],links=[]))
        p['claims'].append(dict(text=r['content'],evidence_ids=[r['id']],revisions={r['id']:digest(r)}))
        for target in re.findall(r'\[\[(.*?)\]\]',r['content']):
            p['links'].append(dict(target=target,predicate='原文引用',quote=r['content'],evidence_id=r['id']))
    return dict(records=records,pages=list(pages.values()),revisions={k:digest(v) for k,v in records.items()},draft_id='测试版')


@contextmanager
def released(rows):
    loader=Mock(return_value=rows)
    # 固定发布夹具不包含数据库专题；专题审核与授权另由真实事务专项测试覆盖。
    with patch('app.service.compiled_wiki.published',side_effect=lambda u,s:manifest(loader(),s)),patch('app.service.wiki_release_store.denied',return_value=set()),patch('app.service.wiki_answers.list_answers',return_value=dict(items=[])):
        yield loader
