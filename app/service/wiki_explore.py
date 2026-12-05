"""两个当前空间内的只读探索视图：Wiki 库、原文↔分块关系图。

权限铁律：先看身份可见该空间（list_spaces_for_user），再取该空间数据；
不接收前端传来的其他空间标识作为授权依据。撤回与删除屏障沿用既有读取边界。
"""
from app.service.member_service import ApiError
from app.service.space_service import list_spaces_for_user, KNOWLEDGE_TYPES


def _visible_space(user, space_id):
    """先授权再取数：space_id 必须在该身份可见空间内，否则 403。"""
    if not user:
        raise ApiError(401, '需要身份')
    space = next((s for s in list_spaces_for_user(user) if s['space_id'] == space_id), None)
    if not space:
        raise ApiError(403, '无权阅读该空间')
    return space


def library(user, space_id, day=None):
    """当前空间的 Wiki 库：发布版本 + 主题页总览。

    单个空间走 build_pages()（内部已授权 + 过撤回/删除屏障），
    因此结果与主题知识页同源，但按发布版本汇总，便于看当前空间的产出规模。
    """
    from datetime import date
    from app.service.wiki_knowledge import build_pages
    space = _visible_space(user, space_id)
    if day is None:
        page_day = date.today()
    elif hasattr(day, 'isoformat'):
        page_day = day
    else:
        page_day = date.fromisoformat(day)
    book = build_pages(user, space_id, page_day)
    pages = [dict(id=p['id'], title=p['title'], category=p.get('category_label', ''),
                  claim_count=len(p.get('claims', [])),
                  evidence_count=len(p.get('current', [])),
                  source_count=len(p.get('sources', [])),
                  sources=list(p.get('sources', [])),
                  conflict=bool(p.get('conflict')),
                  claims=[dict(text=c.get('text', ''), evidence_ids=list(c.get('evidence_ids', [])))
                          for c in p.get('claims', [])],
                  current=[dict(id=r['id'], content=r['content'], source_id=r['source_id'],
                                source=r.get('source', ''), updated_at=str(r.get('updated_at', '')))
                           for r in p.get('current', [])])
             for p in book['pages']]
    return dict(space_id=space_id, space=space['name'], space_type=space.get('space_type'),
                my_role=space.get('my_role'), release_id=book.get('release_id'),
                compiler_status=book.get('compiler_status'), as_of=book.get('as_of'),
                page_count=len(pages), pages=pages)


def document_evidence(user, space_id, block_id, release_id):
    """以可见发布分块为入口，不允许用任意来源编号直接读取文档。"""
    from app.service.compiled_wiki import published
    from app.store.mysql_client import query
    space = _visible_space(user, space_id)
    release = published(user, space_id) or {}
    if release.get('draft_id') != release_id:
        raise ApiError(409, 'Wiki 已更新，请刷新后重试')
    r = release.get('records', {}).get(block_id)
    if not r or r.get('space_id') != space_id:
        raise ApiError(404, '该依据已不可见')
    rows = query('SELECT d.content FROM source_documents d JOIN knowledge_contents k '
                 'ON k.source_id=d.source_id WHERE k.id=%s AND k.project_id=%s AND d.source_id=%s',
                 (block_id, space['project_id'] or 'general', r['source_id']))
    if not rows:
        raise ApiError(404, '来源文档不可用')
    # 整份原文可能包含同源已删除切片，遇到这种情形不下发全文。
    if query('SELECT 1 FROM wiki_deleted_blocks WHERE space_id=%s AND source_id=%s LIMIT 1',
             (space_id,r['source_id'])):
        raise ApiError(409, '来源含受限段落，不能展示全文')
    text = rows[0]['content'] or ''
    a,b = r.get('start'),r.get('end')
    if not (isinstance(a,int) and isinstance(b,int) and 0<=a<b<=len(text) and text[a:b]==r['content']):
        raise ApiError(409, '无法核对原文位置')
    return dict(before=text[:a], passage=text[a:b], after=text[b:])


def source_block_map(user, space_id):
    """当前空间的原文↔分块：每份原文切成哪些分块。

    分块带 start/end 锚点、激活状态、主题归属；已撤回来源整份不展示，
    已删除分块不展示。授权与撤回/删除屏障均复用既有读取边界。
    """
    from app.service.compiled_wiki import published
    from app.service.wiki_release_store import denied, deleted
    from app.store.mysql_client import query
    space = _visible_space(user, space_id)
    project = space['project_id'] or 'general'
    release = published(user, space_id)
    revoked = denied(space_id) if release else set()
    gone = deleted(space_id)
    rows = query(
        'SELECT k.id,k.title,k.type,k.active,k.start,k.end,k.section_path,k.content,k.updated_at,'
        'd.source_id,d.name,d.source_type,d.generated_at '
        'FROM knowledge_contents k JOIN source_documents d ON d.source_id=k.source_id '
        'WHERE k.project_id=%s ORDER BY d.source_id,k.start,k.id', (project,))
    by_source = {}
    for r in rows:
        src = r['source_id']
        if src in revoked or r['id'] in gone:
            continue
        if src not in by_source:
            by_source[src] = dict(source_id=src, name=r['name'], source_type=r['source_type'],
                                  generated_at=str(r['generated_at'] or ''),
                                  blocks=[], active_count=0, inactive_count=0)
        block = dict(id=r['id'], title=r['title'], type=r['type'],
                     knowledge_type=KNOWLEDGE_TYPES.get(r['type'], r['type']),
                     active=bool(r['active']), start=r.get('start'), end=r.get('end'),
                     section_path=r.get('section_path'), content=r['content'],
                     updated_at=str(r['updated_at'] or ''))
        by_source[src]['blocks'].append(block)
        if block['active']:
            by_source[src]['active_count'] += 1
        else:
            by_source[src]['inactive_count'] += 1
    sources = sorted(by_source.values(), key=lambda s: (s['name'], s['source_id']))
    for s in sources:
        s['block_count'] = len(s['blocks'])
    return dict(space_id=space_id, space=space['name'], my_role=space.get('my_role'),
                release_id=(release or {}).get('draft_id') if isinstance(release, dict) else None,
                source_count=len(sources), block_count=sum(s['block_count'] for s in sources),
                sources=sources)
