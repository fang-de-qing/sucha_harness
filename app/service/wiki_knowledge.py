"""主题页与关联网络：每次先读当前授权事实，派生内容不能绕过撤回和日期。"""
import hashlib
import json
import re
from collections import defaultdict
from functools import lru_cache
from datetime import date

from app.capability.retriever import hard_filter, tokenize
from app.service.knowledge_db import load_retrievable_items
from app.service.member_service import ApiError
from app.service.space_service import list_spaces_for_user, KNOWLEDGE_TYPES

from pathlib import Path
CACHE_ROOT = Path(__file__).resolve().parents[2] / 'data' / 'wiki'


@lru_cache(maxsize=512)
def _markdown_terms(text, aliases):
    """仅在本次授权与文件校验之后复用分词结果。"""
    return frozenset(tokenize(text+' '+' '.join(aliases)))


def build_pages(user, space_id, day=None, history=False, source_type='', include_inactive=True, reader=False):
    if history:
        raise ApiError(410, '不再提供知识版本历史')
    spaces = {s['space_id']: s for s in list_spaces_for_user(user)}
    if not user:
        raise ApiError(401, '需要身份')
    if space_id not in spaces:
        raise ApiError(403, '无权阅读该空间')
    from app.service.ingest_service import SOURCE_TYPES
    if source_type and source_type not in SOURCE_TYPES:
        raise ApiError(400, '未知来源类型')
    when = (day or date.today()).isoformat()
    project = spaces[space_id]['project_id'] or 'general'
    from app.service.compiled_wiki import published, overlay
    from app.service.wiki_release_store import denied
    release = published(user, space_id)
    revoked = denied(space_id) if release else set()
    items = [r for r in (release or {}).get('records', {}).values()
             if r.get('source_id') not in revoked and r.get('space_id') == space_id
             and (not source_type or r.get('source_type') == source_type)]
    items, _ = hard_filter(items, project)
    book = dict(can_publish=spaces[space_id].get('my_role')=='项目owner',space=spaces[space_id]['name'], space_id=space_id, as_of=when, pages=[], edges=[])
    result = overlay(book, release, items)
    if book['can_publish'] and release:
        from app.service.wiki_governance import load_policy
        policy=load_policy()['compile_digest']
        prior=release.get('compilation_policies',{})
        result['policy_migration_pending']=sum(prior.get(r['id'],'legacy')!=policy for r in items)
    if reader and release:
        from app.service.compiled_wiki import read, visible
        from app.service.wiki_reader import changes
        parent = read(space_id, release.get('parent'))
        previous_rows = visible(space_id, parent.get('records', {})).values() if parent else []
        previous_rows, _ = hard_filter([r for r in previous_rows if r.get('space_id') == space_id
                                       and (not source_type or r.get('source_type') == source_type)], project)
        result['changes'] = changes(overlay(book, parent, previous_rows), result)
        from app.service.compiled_wiki import folder
        from app.service.wiki_reader import markdown_view
        markdown_view(result, folder(space_id)/'markdown')
        from app.service.wiki_governance import lint_projection
        result['lint'] = lint_projection(result)
    return result


def search_pages(user, project, question, as_of):
    """先定位主题，再读取整页当前证据；关联页仅作为导航，不自动充当依据。"""
    from app.service.wiki_governance import operation,require_capability,validate_output
    spec=operation('query')
    for capability in ('read_index','read_pages','read_original_evidence'):
        require_capability(spec,capability)
    max_chars=min(24000,int(spec['budget']['max_evidence_chars']))
    seed_pages=min(3,int(spec['budget']['max_seed_pages']))
    if min(max_chars,seed_pages)<1:raise ValueError('查询预算无效')
    # 公共空间在权限层是 project_id=None，问答层统一按 general 处理；
    # 与 build_pages() 的映射保持一致，否则公共空间 Wiki 检索永远为空。
    space = next((s for s in list_spaces_for_user(user)
                  if (s.get('project_id') or 'general') == project), None)
    if not space:
        return dict(backend='wiki', candidates=[], filtered_out=[], pages=[], count=0)
    book = build_pages(user, space['space_id'], date.fromisoformat(as_of), include_inactive=False)
    words = tokenize(question)
    # 项目名、普遍出现在目录里的背景词不能支配主题排序。
    for name in (space.get('name', ''), project, '项目', '当前', '现在', '多少', '请问'):
        words -= tokenize(name)
    title_frequency = defaultdict(int)
    for page in book['pages']:
        for token in tokenize(page['title']):
            title_frequency[token] += 1
    background = {token for token, count in title_frequency.items() if len(book['pages']) >= 4 and count / len(book['pages']) > .6}
    words -= background
    # 从已发布的 Markdown 页面中查找结论，不再按标题、别名、正文手调比例。
    from app.service.compiled_wiki import folder
    from app.service.wiki_reader import markdown_view
    from math import log1p
    markdown_view(book, folder(space['space_id'])/'markdown', read_files=True)
    documents = []
    frequencies = defaultdict(int)
    for page in book['pages']:
        # 外链和来源目录不充当本页的业务事实。引用映射仍在受控发布清单中。
        text = page['markdown'][:page['markdown_facts_end']]
        tokens = _markdown_terms(text,tuple(page.get('aliases', [])))
        documents.append((page,tokens))
        for term in words & tokens:
            frequencies[term] += 1
    # 已审核专题只帮助定位原始证据，专题回答本身永不进入 evidence。
    from app.service.wiki_answers import list_answers
    from app.service.compiled_wiki import published
    release = published(user, space['space_id']) or {}
    for topic in list_answers(user, space['space_id'], release)['items']:
        if topic['status'] != 'published':
            continue
        rows = [release['records'][i] for i in topic['evidence_ids']]
        if any(not any(r['id']==i for p in book['pages'] for r in p['current']) for i in topic['evidence_ids']):
            continue
        page = dict(id='answer-'+topic['id'],title=topic['title'],category='saved',
                    current=rows,related=[],conflict=False)
        tokens = _markdown_terms(topic['answer'],(topic['title'],topic['question']))
        documents.append((page,tokens))
        for term in words & tokens:
            frequencies[term] += 1
    ranked = []
    for page,tokens in documents:
        score = sum(log1p((len(documents)-frequencies[t]+.5)/(frequencies[t]+.5)) for t in words & tokens)
        if page['category'] == 'lesson' and not any(w in question for w in ('经验', '历史', '复盘', '案例', '上次')):
            score *= .25
        if score:
            ranked.append((score, page))
    ranked.sort(key=lambda pair: (-pair[0], pair[1]['id']))
    # 多事项问题优先覆盖不同主题词，避免三份近似期限条目挤掉操作能力依据。
    selected, covered, remaining = [], set(), list(ranked)
    while remaining and len(selected) < seed_pages:
        if selected:
            remaining = [pair for pair in remaining if (words & tokenize(pair[1]['title'])) - covered]
            if not remaining:
                break
        def coverage(pair):
            terms = words & tokenize(pair[1]['title'])
            return pair[0] * (.15 + len(terms - covered) / max(1, len(terms)))
        chosen = max(remaining, key=coverage)
        remaining.remove(chosen)
        selected.append(chosen[1])
        covered |= words & tokenize(chosen[1]['title'])
    # 两跳关联扩展后重新按问题相关性筛选，不把同源的无关规则硬塞进答案。
    scores = {p['id']: s for s, p in ranked}
    selected_ids = {p['id'] for p in selected}
    frontier = set(selected_ids)
    expanded = []
    for hop in range(2):
        next_frontier = set()
        for page in book['pages']:
            if page['id'] in selected_ids or page['id'] not in scores:
                continue
            via = [r for r in page['related'] if r['id'] in frontier and
                   (words & tokenize(page['title'])) - covered]
            if len(selected) >= 5 or scores[page['id']] < ranked[0][0] * .35:
                continue
            if via:
                expanded.append(dict(id=page['id'], hop=hop + 1, via=[r['id'] for r in via]))
                next_frontier.add(page['id'])
                selected_ids.add(page['id'])
                selected.append(page)
        frontier = next_frontier
    # 按"完整事实单元"（单条证据）装载，不按整页跳过：
    # 热门主题一页可能十几条，整页计费会让最相关的那条也进不来（零召回）。
    # 页内先按证据与问题的相关度排序，再逐条装入预算；单条自身超限则整条舍弃
    # （不截断半条事实，保持 text==原文区间 的不变量）。
    candidates, used, chars, dropped = [], [], 0, []
    for page in selected:
        rows = [dict(r, wiki_phase='current', wiki_as_of=as_of) for r in page['current']]
        # 证据级相关分：问题词在正文里的命中数。页分保持页间排序，相关分决定页内先后。
        # 当前激活证据按相关度排序。
        def evidence_score(r):
            return scores[page['id']] + 4 * len(words & tokenize(r['content']))
        rows.sort(key=lambda r: (-evidence_score(r), r['id']))
        page_added = []
        for r in rows:
            if any(c['item']['id']==r['id'] for c in candidates):
                continue
            cost = len(r['content'])
            if cost > max_chars:
                dropped.append(dict(id=r['id'], page_id=page['id'], reason='single_item_over_budget', chars=cost))
                continue
            if chars + cost > max_chars:
                dropped.append(dict(id=r['id'], page_id=page['id'], reason='budget_exhausted', chars=cost))
                continue
            candidates.append(dict(item=r, score=evidence_score(r)))
            page_added.append(r['id'])
            chars += cost
        if page_added:
            used.append(dict(id=page['id'], title=page['title'], related=page['related'],
                             conflict=page['conflict'], included=page_added))
    # 目标证据进前列：整体按证据分降序（页分 + 相关分），供上层按 Recall@5 取前五。
    # 全部候选都是当前激活知识。
    candidates.sort(key=lambda c: (-c['score'], c['item']['id']))
    truncated = len(dropped) > 0 or len(used) < len(selected)
    options = []
    matched_budget_subjects = []
    if '预算' in question and not any(x in question for x in ('各','所有','分别','总览','对比')):
        # 只对能区分对象的同类主题询问，不让用户替系统裁决规则冲突。
        for page in book['pages']:
            m = re.fullmatch(r'([\u4e00-\u9fff]{2,10})预算(?:上限|额度|限额)?', page['title'])
            if m and m[1] not in options:
                options.append(m[1])
        matched_budget_subjects = [o for o in options if o+'预算' in question]
        if not 2 <= len(options) <= 5 or any(o in question for o in options):
            options = []
    return validate_output(spec,dict(backend='wiki', used_backends=['wiki'], candidates=candidates, clarification_options=options,
                matched_budget_subjects=matched_budget_subjects,
                filtered_out=[], retrieval_surface='published_markdown', pages=used, graph_expansion=expanded, dropped=dropped,
                count=len(candidates), truncated=truncated))


def knowledge_graph(book, limit=120):
    """连通分组用于着色，不把它冒充语义社区检测。"""
    pages = book['pages'][:limit]
    ids = {p['id'] for p in pages}
    edges = [e for e in book['edges'] if e['src'] in ids and e['dst'] in ids]
    neighbors = {pid: set() for pid in ids}
    for e in edges:
        neighbors[e['src']].add(e['dst'])
        neighbors[e['dst']].add(e['src'])
    nodes = [dict(id=p['id'], label=p['title'], type='page', category=p['category_label'],
                  degree=len(neighbors[p['id']]),
                  evidence_count=len(p['evidence']), active_count=len(p['current']), inactive_count=len(p.get('inactive', [])), conflict=p['conflict']) for p in pages]
    return dict(nodes=nodes, edges=edges, truncated=len(book['pages']) > limit,
                insights=dict(isolated=[n['id'] for n in nodes if not n['degree']],
                              conflicts=[n['id'] for n in nodes if n['conflict']]),
                note='连线仅表示有原句支持的定向关系；没有明确关系的主题可以独立存在。')


async def synthesize_page(user, space_id, page_id, day=None, source_type=''):
    """按当前合法输入缓存模型整理稿；来源、权限或日期变化后旧稿不可命中。"""
    import re
    from app.capability.llm import complete, model_role
    book = build_pages(user, space_id, day, source_type=source_type, include_inactive=False)
    page = next((p for p in book['pages'] if p['id'] == page_id), None)
    if page is None:
        raise ApiError(404, '当前没有可读的主题页')
    material = json.dumps(dict(date=book['as_of'], page=page), ensure_ascii=False, sort_keys=True)
    if len(material) > 24000:
        raise ApiError(400, '主题材料过长，请拆分主题后整理')
    from app.config.settings import settings
    fingerprint = hashlib.sha256((material + settings.llm.model + ':整理稿-v1').encode()).hexdigest()
    cache = CACHE_ROOT / (fingerprint + '.json')
    if cache.exists():
        return json.loads(cache.read_text(encoding='utf-8'))
    from app.agent.harness.skills.prompts import WIKI_SYNTH_PROMPT, WikiDraft, parse_llm_json
    with model_role("study"):
        reply = await complete(WIKI_SYNTH_PROMPT, material)
    try:
        result = parse_llm_json(reply, WikiDraft).model_dump()
        allowed = {r['id'] for r in page['evidence']}
        # 引用越界一律整稿作废（不是删掉越界引用了事）。
        for section in result['sections']:
            for claim in section['claims']:
                if not set(claim['evidence_ids']) <= allowed:
                    raise ValueError('无效引用')
        if not any(section['claims'] for section in result['sections']):
            raise ValueError('整理稿没有任何有依据的结论')
    except (ValueError, KeyError, TypeError, AssertionError):
        raise ApiError(502, '整理稿引用校验失败，未发布') from None
    # 模型调用期间也可能发生撤回、权限改变或版本发布，发布前再次核查。
    latest = build_pages(user, space_id, day, source_type=source_type, include_inactive=False)
    latest_page = next((p for p in latest['pages'] if p['id'] == page_id), None)
    if json.dumps(dict(date=latest['as_of'], page=latest_page), ensure_ascii=False, sort_keys=True) != material:
        raise ApiError(409, '依据已发生变化，请刷新主题页后重新整理')
    result.update(page_id=page_id, fingerprint=fingerprint, status='模型整理稿，未经人工审核；原始依据为准')
    cache.parent.mkdir(parents=True, exist_ok=True)
    # 并发写入采用独立临时文件加原子替换。
    from uuid import uuid4
    temp = cache.with_suffix('.' + uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        temp.replace(cache)
    finally:
        temp.unlink(missing_ok=True)
    return result


