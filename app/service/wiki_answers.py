"""回答专题：显式保存、负责人审核，永远回指原始证据而不是自证。"""
import json
import re
from pathlib import Path
from app.store.mysql_client import query
from app.service.member_service import ApiError, get_role
from app.service.space_service import resolve_space
from app.service.knowledge_db import authorize
from app.service import compiled_wiki as wiki
from app.service.wiki_manifest import digest




def _dependencies(row):
    value = row['dependencies']
    return json.loads(value) if isinstance(value, str) else value


def valid(row, release):
    deps = _dependencies(row)
    return bool(deps) and all(i in release.get('records', {}) and
        release.get('revisions', {}).get(i) == revision for i, revision in deps.items())


def save_answer(user, space, run_id, title):
    from app.service.trace_store import TRACE_DIR
    _, project = resolve_space(space_id=space)
    authorize(project, user)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,120}', run_id):
        raise ApiError(400, '无效问答编号')
    path = TRACE_DIR / (run_id + '.json')
    if not path.exists():
        raise ApiError(404, '问答记录不可用，请重新提问')
    trace = json.loads(path.read_text(encoding='utf-8'))
    if trace.get('user_id') != user or trace.get('space_id') != space:
        raise ApiError(403, '只能保存自己在当前空间的回答')
    if trace.get('publication_status', {}).get('route') != 'answer' or not trace.get('reply'):
        raise ApiError(409, '仅能沉淀通过证据校验的正式回答')
    current = wiki.published(user, space) or {}
    original = wiki.read(space, trace.get('wiki_releases', {}).get(space)) or {}
    ids = trace.get('evidence_ids', [])
    deps = {i: original.get('revisions', {}).get(i) for i in ids}
    if not ids or any(not v for v in deps.values()) or not valid(dict(dependencies=deps), current):
        raise ApiError(409, '回答依据已更新或撤回，请重新提问')
    title = title.strip()
    if not title or len(title) > 255 or len(trace['reply']) > 30000:
        raise ApiError(400, '专题标题或回答长度不符合限制')
    # 内容与依赖幂等；重复保存不会重复造页。
    key = digest([space, title, trace['question'], trace['reply'], deps])[:32]
    from app.store.mysql_client import mysql_conn
    with mysql_conn() as conn, conn.cursor() as cur:
        cur.execute('INSERT IGNORE INTO wiki_saved_answers(id,space_id,creator,title,question,answer,'
                    'dependencies,run_id,release_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (key, space, user, title, trace['question'], trace['reply'],
                     json.dumps(deps, ensure_ascii=False), run_id, current['draft_id']))
        if cur.rowcount:
            wiki.store.record_event(cur, space, user, '保存专题草稿', release=current['draft_id'],
                                    details=dict(topic_id=key, evidence_ids=ids))
    return dict(id=key, status='待负责人审核', model_calls=0)


def list_answers(user, space, release=None):
    _, project = resolve_space(space_id=space)
    authorize(project, user)
    owner = get_role(project, user) == 'owner'
    release = wiki.published(user, space) if release is None else release
    release = release or {}
    rows = query('SELECT * FROM wiki_saved_answers WHERE space_id=%s ORDER BY created_at DESC,id', (space,))
    items = []
    for row in rows:
        if row['status'] != 'published' and not owner and row['creator'] != user:
            continue
        deps = _dependencies(row)
        if not valid(row, release):
            if owner or row['creator'] == user:
                items.append(dict(id=row['id'], status='invalid', title='依据已变化，专题不可用',
                                  evidence_ids=[], can_review=False))
            continue
        items.append(dict(id=row['id'], title=row['title'], question=row['question'],
                          answer=row['answer'], status=row['status'], evidence_ids=list(deps),
                          can_review=owner and row['status']=='draft', creator=row['creator'],
                          release_id=row['release_id'], created_at=str(row['created_at'])))
    return dict(items=items, can_review=owner, model_calls=0)


def decide(user, space, topic_id, approve, reason=''):
    _, project = resolve_space(space_id=space)
    authorize(project, user, owner=True)
    current = wiki.published(user, space) or {}
    if not current:
        raise ApiError(409, '空间尚未发布')
    def apply(cur):
        cur.execute('SELECT role FROM project_members WHERE project_id=%s AND user_id=%s FOR UPDATE', (project,user))
        role = cur.fetchone()
        if not role or role[0] != 'owner':
            raise ApiError(403, '当前身份无权审核')
        cur.execute('SELECT * FROM wiki_saved_answers WHERE id=%s AND space_id=%s FOR UPDATE', (topic_id,space))
        raw = cur.fetchone()
        if not raw:
            raise ApiError(404, '专题不存在')
        row = dict(zip([d[0] for d in cur.description],raw))
        if row['status'] != 'draft':
            raise ApiError(409, '专题已处理')
        cur.execute('SELECT source_id FROM wiki_revoked_sources WHERE space_id=%s FOR UPDATE', (space,))
        revoked = {r[0] for r in cur.fetchall()}
        cur.execute('SELECT block_id FROM wiki_deleted_blocks WHERE space_id=%s FOR UPDATE', (space,))
        deleted = {r[0] for r in cur.fetchall()}
        if approve and (not valid(row,current) or any(i in deleted or current['records'][i]['source_id'] in revoked
                                                     for i in _dependencies(row))):
            raise ApiError(409, '专题依据已更新或撤回，请重新生成')
        cur.execute('UPDATE wiki_saved_answers SET status=%s,reviewer=%s WHERE id=%s',
                    ('published' if approve else 'rejected',user,topic_id))
        wiki.store.record_event(cur,space,user,'发布回答专题' if approve else '驳回回答专题',
                                release=current['draft_id'],reason=reason,details=dict(topic_id=topic_id))
    wiki.store.change(space,current['draft_id'],current['draft_id'],apply)
    return dict(id=topic_id,status='published' if approve else 'rejected')
