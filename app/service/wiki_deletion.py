"""分块级删除：仅未激活且未被当前发布版引用，永久屏障不随回滚清除。

与来源级紧急撤回（wiki_revoked_sources）分开：撤回是整份来源的应急处置，
删除是单条候选的日常出口。两者互不影响，且都不能被版本回滚复活。
"""
from app.service.member_service import ApiError
from app.service.knowledge_db import authorize, NotFoundError, SELECT_CONTENT
from app.service.space_service import resolve_space
from app.store.mysql_client import mysql_conn, query
from app.service import wiki_release_store as store
from app.service import compiled_wiki


def delete_pending(knowledge_id, operator_id, space_id=''):
    """负责人删除一条未激活候选；来源原文与兄弟分块保留。"""
    rows = query(SELECT_CONTENT + 'WHERE k.id=%s', (knowledge_id,))
    if not rows:
        raise NotFoundError('知识不存在')
    row = rows[0]
    project = row['project_id']
    authorize(project, operator_id, owner=True)
    space = space_id or ('space_team_public' if project == 'general' else 'space_' + project[5:])
    _, real_project = resolve_space(space_id=space)
    if real_project != project:
        raise ApiError(403, '空间与知识所属项目不符')

    source_id = ''

    def locked(cur):
        nonlocal source_id
        cur.execute('SELECT release_id FROM wiki_release_heads WHERE space_id=%s FOR UPDATE', (space,))
        head = cur.fetchone()
        revision = head[0] if head else None
        cur.execute('SELECT project_id,source_id,active,replaced_by FROM knowledge_contents WHERE id=%s FOR UPDATE', (knowledge_id,))
        fresh = cur.fetchone()
        if not fresh:
            raise NotFoundError('知识不存在')
        if fresh[0] != project:
            raise ApiError(403, '空间与知识所属项目不符')
        if fresh[2]:
            raise ApiError(409, '已激活知识不能删除，请先取消激活')
        if fresh[3]:
            raise ApiError(409, '已被替换的历史记录不能作为候选删除')
        if knowledge_id in store.deleted(space):
            raise ApiError(409, '该分块已删除')
        source_id = fresh[1]
        if source_id in store.denied(space):
            raise ApiError(409, '来源已撤回，不能按候选删除')
        # 发布快照可能含尚未写回 RS 的引用；必须核对当前发布版不引用此 ID。
        release = compiled_wiki.read(space, revision)
        if release and knowledge_id in release.get('records', {}):
            raise ApiError(409, '当前发布版仍引用该分块，请先取消激活')
        cur.execute('INSERT IGNORE INTO wiki_deleted_blocks(space_id,block_id,source_id,operator_id) '
                    'VALUES (%s,%s,%s,%s)', (space, knowledge_id, source_id, operator_id))
        cur.execute('DELETE FROM knowledge_contents WHERE id=%s', (knowledge_id,))
        store.record_event(cur,space,operator_id,'删除候选',details=dict(block_id=knowledge_id,source_id=source_id))

    with mysql_conn() as conn:
        with conn.cursor() as cur:
            cur.execute('INSERT IGNORE INTO wiki_release_heads(space_id) VALUES (%s)', (space,))
            locked(cur)
    _mark_feedback_rejected(source_id, operator_id)
    return dict(id=knowledge_id, decision='deleted', source_id=source_id, source_deleted=False,
                message='候选分块已删除；来源原文与其他分块保留')


def guard(space, block_id):
    """供读取与发布链路调用：已删除分块不得重新成为在线依据。"""
    return block_id in store.deleted(space)


def _mark_feedback_rejected(source_id, operator_id):
    from app.service.review_service import _mark_feedback_rejected as mark
    mark(source_id, operator_id)
