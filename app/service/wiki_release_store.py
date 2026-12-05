"""空间发布指针与撤回屏障；产物先持久化，指针在事务中最后切换。"""
from app.store.mysql_client import mysql_conn, query
from app.service.member_service import ApiError

from app.service.wiki_answers_schema import SAVED_ANSWERS_SCHEMA

SCHEMA = [
    SAVED_ANSWERS_SCHEMA,
    """CREATE TABLE IF NOT EXISTS wiki_operations (
    event_id CHAR(32) PRIMARY KEY, space_id VARCHAR(128) NOT NULL,
    operator_id VARCHAR(64) NOT NULL, operation VARCHAR(32) NOT NULL,
    parent_release CHAR(32) NULL, release_id CHAR(32) NULL,
    reason TEXT NOT NULL, details JSON NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    INDEX ix_wiki_operations_space (space_id,created_at))
    CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS wiki_release_heads (
    space_id VARCHAR(128) PRIMARY KEY, release_id CHAR(32) NULL) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS wiki_revoked_sources (
    space_id VARCHAR(128) NOT NULL, source_id VARCHAR(64) NOT NULL,
    PRIMARY KEY(space_id,source_id)) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS wiki_deleted_blocks (
    space_id VARCHAR(128) NOT NULL, block_id VARCHAR(32) NOT NULL,
    source_id VARCHAR(64) NOT NULL, operator_id VARCHAR(64) NOT NULL,
    deleted_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY(space_id,block_id)) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci""",
]


def record_event(cur, space, user, operation, parent=None, release=None, reason='', details=None):
    """与业务变更使用同一事务；回滚不会留下伪成功事件。"""
    import json
    from uuid import uuid4
    cur.execute('INSERT INTO wiki_operations(event_id,space_id,operator_id,operation,parent_release,'
                'release_id,reason,details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                (uuid4().hex, space, user, operation, parent, release,
                 reason or '未填写原因', json.dumps(details or {}, ensure_ascii=False)))


def operations(user, space):
    """操作史仅向本空间负责人开放，不通过历史日志绕过内容撤回。"""
    from app.service.space_service import resolve_space
    from app.service.knowledge_db import authorize
    import json
    _, project = resolve_space(space_id=space)
    authorize(project, user, owner=True)
    rows = query('SELECT * FROM wiki_operations WHERE space_id=%s ORDER BY created_at DESC,event_id DESC LIMIT 200', (space,))
    lines = ['# 知识库操作史', '', '最近 200 次操作；不包含历史知识正文。', '']
    for row in rows:
        row['created_at'] = str(row['created_at'])
        if isinstance(row['details'], str):
            row['details'] = json.loads(row['details'])
        lines.append('- ' + ' ｜ '.join(str(row[k]).replace('\n', ' ') for k in
                     ('created_at', 'operator_id', 'operation', 'reason')))
    markdown='\n'.join(lines)+'\n'
    from app.service.compiled_wiki import folder
    from uuid import uuid4
    path=folder(space)/'operations'/'log.md'
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.'+uuid4().hex+'.tmp')
    try:
        temp.write_text(markdown,encoding='utf-8');temp.replace(path)
    finally:temp.unlink(missing_ok=True)
    return dict(items=rows, markdown=markdown)


def head(space):
    rows = query('SELECT release_id FROM wiki_release_heads WHERE space_id=%s', (space,))
    return rows[0]['release_id'] if rows else None


def denied(space):
    return {r['source_id'] for r in query(
        'SELECT source_id FROM wiki_revoked_sources WHERE space_id=%s', (space,))}


def deleted(space):
    """分块级删除屏障：不随版本回滚清除，与来源级紧急撤回分开。"""
    return {r['block_id'] for r in query(
        'SELECT block_id FROM wiki_deleted_blocks WHERE space_id=%s', (space,))}


def change(space, expected, release, validate):
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            cur.execute('INSERT IGNORE INTO wiki_release_heads(space_id) VALUES (%s)', (space,))
            cur.execute('SELECT release_id FROM wiki_release_heads WHERE space_id=%s FOR UPDATE', (space,))
            if cur.fetchone()[0] != expected:
                raise ApiError(409, '发布版本已改变，请刷新')
            validate(cur)
            cur.execute('UPDATE wiki_release_heads SET release_id=%s WHERE space_id=%s', (release, space))
