"""三层 Wiki：固定 RS 快照、不可变版本与原子发布。"""
import json
import hashlib
import re
from contextvars import ContextVar
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from app.config.settings import settings
from app.service.knowledge_db import authorize, load_rs_items, SELECT_CONTENT, _record
from app.service.space_service import resolve_space
from app.service.member_service import ApiError
from app.service.llm_wiki_compiler import compile_book
from app.service.wiki_manifest import digest, prepare
from app.service import wiki_release_store as store

ROOT = settings.paths.runs_dir / 'compiled-wiki'
fingerprint = digest
_pins = ContextVar('wiki_request_releases', default=None)


@contextmanager
def query_snapshot():
    """仅固定版本号；身份权限及紧急撤回屏障始终实时读取。"""
    versions = {}
    token = _pins.set(versions)
    try:
        yield versions
    finally:
        _pins.reset(token)


def folder(space):
    return ROOT / hashlib.sha256(space.encode()).hexdigest()[:24]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.' + uuid4().hex + '.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


def read(space, version, _level=0):
    if not version:
        return None
    if not re.fullmatch('[0-9a-f]{32}', version):
        raise ApiError(400, '无效版本编号')
    from app.service.wiki_delta import INTERVAL,decode
    if _level>INTERVAL:raise ApiError(409,'Wiki 差分链过长')
    data=json.loads((folder(space) / 'versions' / (version + '.json')).read_text(encoding='utf-8'))
    if data.get('format')=='wiki-delta-1':
        data=decode(read(space,data['parent'],_level+1),data)
    if data.get('draft_id')!=version or data.get('space_id')!=space:raise ApiError(409,'Wiki 版本与路径不符')
    return data


def save_draft(space,result):
    from app.service.wiki_delta import encode
    save(folder(space)/'drafts'/(result['draft_id']+'.json'),encode(read(space,result['parent']),result))


def visible(space, records):
    """发布快照的统一读取边界：来源撤回与分块删除都要过滤。"""
    blocked = store.denied(space)
    gone = store.deleted(space)
    return {i: r for i, r in records.items() if r['source_id'] not in blocked and i not in gone}


def snapshot(user, space):
    blocked = store.denied(space)
    gone = store.deleted(space)
    return sorted((r for r in load_rs_items(user) if r['space_id'] == space
                   and r['source_id'] not in blocked and r['id'] not in gone), key=lambda r:r['id'])


async def draft(user, space):
    _, project = resolve_space(space_id=space)
    authorize(project, user, owner=True)
    base = read(space, store.head(space))
    rows = snapshot(user, space)
    result = await prepare(space, rows, base, compile_book, folder(space) / 'jobs' / uuid4().hex)
    result['fingerprint'] = digest(rows)
    save_draft(space,result)
    return result


def publish(user, space, draft_id, reason=""):
    if not isinstance(reason,str) or len(reason)>2000:
        raise ApiError(400,"修改原因最多 2000 字")
    _, project = resolve_space(space_id=space)
    authorize(project, user, owner=True)
    if not isinstance(draft_id,str) or not re.fullmatch('[0-9a-f]{32}', draft_id):
        raise ApiError(400, '无效草稿编号')
    path = folder(space) / 'drafts' / (draft_id + '.json')
    if not path.exists():
        raise ApiError(404, '没有该草稿')
    result = json.loads(path.read_text(encoding='utf-8'))
    from app.service.wiki_delta import encode,decode
    if result.get('format')=='wiki-delta-1':
        result=decode(read(space,result['parent']),result)
    result.pop('_delta_depth',None)
    if (result.get('draft_id') != draft_id or result.get('space_id') != space or
        result.get('schema') != 2):
        raise ApiError(409,'草稿清单与目标空间或版本不符')
    from app.service.wiki_governance import load_policy, lint_release
    if result.get('governance') and result['governance']['digest'] != load_policy()['digest']:
        raise ApiError(409, '编译规则已更新，请重新预览')
    if lint_release(result)['errors']:
        raise ApiError(409, 'Wiki 结构巡检未通过')
    from app.service.wiki_artifacts import checksums,persist
    if result.get('artifacts') and result['artifacts']!=checksums(result):
        raise ApiError(409,'发布 Markdown 清单已损坏')
    records=result['records']
    revisions={i:digest(row) for i,row in records.items()}
    coverage={}
    for page in result['pages']:
        for claim in page['claims']:
            for i in claim['evidence_ids']:
                if i not in revisions or claim['revisions'].get(i)!=revisions[i] or claim['text'] not in records[i]['content']:
                    raise ApiError(409,'草稿结论或引用修订已损坏')
                coverage.setdefault(i,set()).add(page['id'])
        for link in page['links']:
            i=link['evidence_id']
            if i not in records or not link['quote'] or link['quote'] not in records[i]['content']:
                raise ApiError(409,'草稿关系原句已损坏')
    if (revisions!=result['revisions'] or set(coverage)!=set(records) or
        {i:sorted(v) for i,v in coverage.items()}!=result['coverage'] or
        digest([records[i] for i in sorted(records)])!=result['fingerprint']):
        raise ApiError(409,'草稿快照或覆盖清单不一致')
    def validate(cur):
        cur.execute('SELECT role FROM project_members WHERE project_id=%s AND user_id=%s FOR UPDATE',(project,user))
        role=cur.fetchone()
        if not role or role[0]!='owner':raise ApiError(403,'当前身份无权发布')
        rows=[]
        if 'activation' not in result:
            cur.execute(SELECT_CONTENT + 'WHERE k.project_id=%s AND k.active=1 ORDER BY k.id FOR UPDATE', (project,))
            cols = [d[0] for d in cur.description]
            rows = [_record(dict(zip(cols, row))) for row in cur.fetchall()]
        cur.execute('SELECT source_id FROM wiki_revoked_sources WHERE space_id=%s FOR UPDATE', (space,))
        blocked = {r[0] for r in cur.fetchall()}
        if 'activation' in result:
            from app.service.wiki_activation import apply_locked
            apply_locked(cur,project,space,result,rows,blocked)
        elif digest(sorted((r for r in rows if r['source_id'] not in blocked),key=lambda r:r['id'])) != result['fingerprint']:
            raise ApiError(409, '依据已改变，请重新编译')
        plan=result.get('activation', {})
        operation=('激活' if plan.get('active') else '取消激活') if plan else '编译发布'
        store.record_event(cur,space,user,operation,result.get('parent'),draft_id,reason=reason,
                           details=dict(added=result.get('added',[]),changed=result.get('changed',[]),removed=result.get('removed',[]),
                                        governance=result.get('governance',{})))
        result.update(status='已发布', published_by=user)
        target=folder(space) / 'versions' / (draft_id + '.json')
        if target.exists() and {k:v for k,v in read(space,draft_id).items() if k!='_delta_depth'}!=result:
            raise ApiError(409,'版本产物已存在，禁止覆盖')
        persist(result,folder(space)/'versions'/draft_id)
        if not target.exists():
            save(target,encode(read(space,result['parent']),result))
    try:
        store.change(space, result['parent'], draft_id, validate)
    except OSError as exc:
        raise ApiError(503,'版本文件写入失败，数据库状态未切换') from exc
    return result


def published(user, space):
    """读取已发布版本，并在此处统一施加来源撤回与分块删除屏障。"""
    _, project = resolve_space(space_id=space)
    authorize(project, user)
    pins = _pins.get()
    if pins is None:
        release = read(space,store.head(space))
    else:
        if space not in pins:
            pins[space] = store.head(space)
        release = read(space,pins[space])
    if not release or not isinstance(release, dict):
        return release
    result = dict(release)
    result['records'] = visible(space, release.get('records', {}))
    return result


def rollback(user, space, expected):
    """只回到当前版本的直接前版，撤回屏障独立于发布历史。"""
    _, project = resolve_space(space_id=space)
    authorize(project,user,owner=True)
    current = read(space,store.head(space))
    if not current or current['draft_id'] != expected or not current.get('parent'):
        raise ApiError(409,'没有可回滚的前版或当前版本已变化')
    parent = read(space,current['parent'])
    # 删除屏障优先于版本历史：回滚若把已删除分块带回在线依据，必须拒绝。
    gone = store.deleted(space)
    if gone & set(parent.get('records', {})):
        raise ApiError(409, '目标版本含已删除分块，不能回滚复活')
    def restore(cur):
        cur.execute('SELECT block_id FROM wiki_deleted_blocks WHERE space_id=%s FOR UPDATE', (space,))
        if {r[0] for r in cur.fetchall()} & set(parent.get('records', {})):
            raise ApiError(409, '目标版本含已删除分块，不能回滚复活')
        if current.get('activation'):
            from app.service.wiki_activation import undo_locked
            undo_locked(cur,current)
        store.record_event(cur,space,user,"回滚",expected,parent["draft_id"])
    store.change(space,expected,parent['draft_id'],restore)
    return dict(release_id=parent['draft_id'],status='已回滚')


def overlay(book, compiled, items):
    """同一份发布快照同时投影结论、关系和原文，不二次读取版本指针。"""
    lookup = {r['id']:r for r in items}
    pages, edges, titles = [], [], {}
    for p in (compiled or {}).get('pages', []):
        claims = [c for c in p['claims'] if all(i in lookup and
                  digest(lookup[i]) == c['revisions'][i] for i in c['evidence_ids'])]
        if not claims:
            continue
        rows = [lookup[i] for i in dict.fromkeys(i for c in claims for i in c['evidence_ids'])]
        titles[p['title']] = p['id']
        pages.append(dict(id=p['id'], title=p['title'], aliases=p['aliases'], category=rows[0]['knowledge_type'],
            category_label='已发布主题', current=rows, evidence=rows, inactive=[], future=[], history=[],
            conflict=len({r['content'] for r in rows if r['knowledge_type']=='rule'})>1,
            gaps=[], sources=sorted({r['source_id'] for r in rows}), related=[], claims=claims))
    for p in (compiled or {}).get('pages', []):
        for link in p['links']:
            i = link['evidence_id']
            if (p['title'] not in titles or link['target'] not in titles or i not in lookup or
                    digest(lookup[i]) != compiled['revisions'][i]):
                continue
            edges.append(dict(src=p['id'],dst=titles[link['target']],rel=link.get('predicate','原文引用'),
                         quote=link['quote'],evidence_id=i,weight=1,sources=[lookup[i]['source_id']]))
    from app.service.wiki_reader import project_archive_steps
    project_archive_steps(pages, edges)
    for p in pages:
        p['related']=[dict(id=e['dst'] if e['src']==p['id'] else e['src'],reason=e['rel'],weight=1)
                      for e in edges if p['id'] in (e['src'],e['dst'])]
    return dict(book,pages=pages,edges=edges,release_id=(compiled or {}).get('draft_id'),
                previous_release=(compiled or {}).get('parent'),
                compiler_status='已发布三层 Wiki' if compiled else '尚未发布')
