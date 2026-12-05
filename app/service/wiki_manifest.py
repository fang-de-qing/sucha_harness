"""发布清单：稳定主题、分块修订、差量重编和双向追溯。"""
import hashlib
import json
import re
from copy import deepcopy
from collections import defaultdict
from uuid import uuid4


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def dependencies(page):
    return {i for claim in page['claims'] for i in claim['evidence_ids']} | {
        link['evidence_id'] for link in page['links']}


def groups(rows):
    from app.service.wiki_governance import operation
    budget=operation('ingest')['budget']
    limit=min(4,int(budget['max_batch_rows'])); chars=min(16000,int(budget['max_batch_chars']))
    if min(limit,chars)<1:raise ValueError('编译预算无效')
    batch, size = [], 0
    for row in rows:
        cost = len(json.dumps(row, ensure_ascii=False))
        if cost>chars:raise ValueError('单条编译输入超出预算')
        if batch and (len(batch) >= limit or size + cost > chars):
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += cost
    if batch:
        yield batch


async def prepare(space, rows, previous, compile_batch, directory, *, migrate_policy=True):
    """只给模型送受影响的证据；清单始终覆盖完整目标快照。"""
    from app.service.wiki_governance import load_policy, operation
    policy = load_policy()
    operation('ingest')
    old = previous or {}
    records = {r['id']: r for r in rows}
    if len(records) != len(rows) or any(r['space_id'] != space for r in rows):
        raise ValueError('分块编号重复或空间不匹配')
    revisions = {i: digest(r) for i, r in records.items()}
    before = old.get('revisions', {})
    dirty = {i for i in before.keys() | revisions.keys() if before.get(i) != revisions.get(i)}
    # 普通激活/取消只处理数据变化；负责人显式编译才迁移未变的旧规则产物。
    previous_policies=old.get('compilation_policies',{})
    if migrate_policy:
        dirty |= {i for i in records if previous_policies.get(i,old.get('governance',{}).get('compile_digest')) != policy['compile_digest']}
    pages = {}
    old_pages = old.get('pages', [])
    # 旧结论是逐字摘录，不是不可拆分的摘要。仅剪除失效引用，不扩大到整张热门主题。
    for original in old_pages:
        p = deepcopy(original)
        kept = []
        for claim in p['claims']:
            ids = [i for i in claim['evidence_ids'] if i not in dirty]
            if ids:
                kept.append(dict(claim,evidence_ids=ids))
        if kept:
            p['claims'] = kept
            p['links'] = [link for link in p['links'] if link['evidence_id'] not in dirty]
            pages[p['id']] = p
    cost = dict(model_calls=0, model_input_rows=0, cache_hits=0)
    ordered=sorted((r for r in rows if r['id'] in dirty),key=lambda r:(r.get('topic',''),r['id']))
    for n, batch in enumerate(groups(ordered)):
        book = await compile_batch(space, batch, directory / str(n))
        stats=book.get('compile_cost', {})
        cost['model_calls'] += stats.get('model_calls',0)
        cost['model_input_rows'] += stats.get('model_input_rows',0)
        cost['cache_hits'] += stats.get('cache_hits',0)
        for p in book['pages']:
            ids = dependencies(p)
            if not ids <= records.keys():
                raise ValueError('跨版本引用')
            aliases = {records[i].get('topic', '') for i in ids} - {''}
            candidates = [q for q in old_pages if q['title'] == p['title']]
            if not candidates:
                candidates = [q for q in old_pages if dependencies(q) & ids
                              and set(q.get('aliases', [])) & aliases]
            if not candidates:
                candidates = [q for q in old_pages if set(q.get('aliases', [])) & aliases
                              and not (dependencies(q) & records.keys())]
            alias_merge=False
            if not candidates and len(book['pages'])==1:
                candidates=[q for q in old_pages if q['title'] in aliases or set(q.get('aliases',[])) & aliases]
                alias_merge=len(candidates)==1
            pid = (candidates[0]['id'] if len(candidates) == 1 else
                   'topic-' + digest([space, p['title']])[:24])
            if pid in pages and pages[pid]['title'] != p['title'] and not alias_merge:
                # 旧主题拆成两页时，不能因为共用一个分块就把新页面重新吞并。
                pid = 'topic-' + digest([space, p['title']])[:24]
            target = pages.setdefault(pid, dict(id=pid, title=p['title'], aliases=[], claims=[], links=[]))
            target['aliases'] = sorted(set(target['aliases']) | aliases | {p['title']})
            target['claims'].extend(p['claims'])
            target['links'].extend(p['links'])

    coverage = defaultdict(set)
    title_ids = defaultdict(set)
    for p in pages.values():
        for title in [p['title'], *p['aliases']]:
            title_ids[title].add(p['id'])
    for p in pages.values():
        for c in p['claims']:
            for i in c['evidence_ids']:
                if i not in records or c['text'] not in records[i]['content']:
                    raise ValueError('结论无法追溯到本版原文')
                coverage[i].add(p['id'])
            c['revisions'] = {i: revisions[i] for i in c['evidence_ids']}
        retained = []
        # 显式引用可跨编译批次，不根据同源或相似度猜关系。
        for c in p['claims']:
            for i in c['evidence_ids']:
                for sentence in re.findall(r'[^。！？\n]+[。！？]?',records[i]['content']):
                    # 跨批次的窄语法：独立陈述、两端全名唯一匹配。否定、设问、条件句不补边。
                    explicit = re.fullmatch(r'([^，；：。！？]+?)用于([^，；：。！？]+)。', sentence.strip())
                    if explicit:
                        left, right = (v.strip() for v in explicit.groups())
                        if title_ids.get(left) == {p['id']} and len(title_ids.get(right, ())) == 1:
                            p['links'].append(dict(target=right, evidence_id=i, quote=sentence.strip(), predicate='用于'))
                    for label in re.findall(r'\[\[([^\[\]]+)\]\]',sentence):
                        if len(title_ids[label])==1 and not any(
                            l['target']==label and l['evidence_id']==i for l in p['links']):
                            p['links'].append(dict(target=label,evidence_id=i,quote=sentence,predicate='原文引用'))
        for link in p['links']:
            i = link['evidence_id']
            if i not in records or not link['quote'] or link['quote'] not in records[i]['content']:
                raise ValueError('关系无法追溯到本版原文')
            target = link.get('target_id')
            if not target and len(title_ids[link['target']]) == 1:
                target = next(iter(title_ids[link['target']]))
            if target in pages and target != p['id']:
                retained.append(dict(link,target_id=target,target=pages[target]['title']))
        p['links'] = list({(l['target_id'],l.get('predicate','原文引用'),l['evidence_id'],l['quote']):l
                           for l in retained}.values())
    if set(coverage) != set(records):
        raise ValueError('存在未覆盖的分块')
    if load_policy()["digest"] != policy["digest"]:
        raise ValueError("编译期间规则已改变，请重新预览")
    result = dict(governance={k: policy[k] for k in ("version", "digest", "compile_digest", "files")}, schema=2, space_id=space, draft_id=uuid4().hex, parent=old.get('draft_id'),
                revisions=revisions, records=records, coverage={k: sorted(v) for k,v in coverage.items()},
                pages=list(pages.values()), compile_cost=cost, recompiled=sorted(dirty & records.keys()),
                added=sorted(records.keys()-before.keys()),
                changed=sorted(i for i in records.keys() & before.keys() if revisions[i]!=before[i]),
                removed=sorted(before.keys() - records.keys()), status='待负责人审核')
    from app.service.wiki_artifacts import checksums
    result['compilation_policies']={i:policy['compile_digest'] if i in dirty else previous_policies.get(i,old.get('governance',{}).get('compile_digest','legacy')) for i in records}
    result['policy_migration_pending']=sum(v!=policy['compile_digest'] for v in result['compilation_policies'].values())
    result['artifacts']=checksums(result)
    return result

