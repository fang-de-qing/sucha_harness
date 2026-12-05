"""显式巡检与问题处理；不调用模型、不自动更改业务事实。"""
import json
from app.service.knowledge_db import authorize
from app.service.member_service import ApiError
from app.service.space_service import resolve_space
from app.service.wiki_knowledge import build_pages
from app.service.wiki_governance import lint_projection
from app.service import wiki_release_store as store
from app.store.mysql_client import query

SCHEMA = """CREATE TABLE IF NOT EXISTS wiki_lint_decisions (
space_id VARCHAR(128) NOT NULL, finding_id CHAR(24) NOT NULL,
status VARCHAR(16) NOT NULL, reason TEXT NOT NULL, operator_id VARCHAR(64) NOT NULL,
updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
PRIMARY KEY(space_id,finding_id)) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"""


def scan(user, space, record=False):
    _, project = resolve_space(space_id=space)
    authorize(project,user,owner=True)
    book = build_pages(user,space)
    result = lint_projection(book)
    decisions = {r['finding_id']:r for r in query('SELECT * FROM wiki_lint_decisions WHERE space_id=%s',(space,))}
    for f in result['findings']:
        d=decisions.get(f['id'],{})
        f.update(status=d.get('status','open'),reason=d.get('reason',''))
    result.update(release_id=book.get('release_id'),scope='当前空间全部可见发布主题')
    if record:
        from app.store.mysql_client import mysql_conn
        with mysql_conn() as conn, conn.cursor() as cur:
            store.record_event(cur,space,user,'结构巡检',release=book.get('release_id'),
                               details=dict(errors=result['errors'],findings=len(result['findings']),model_calls=0))
    return result


def decide(user,space,finding_id,status,reason):
    if status not in ('acknowledged','dismissed') or not reason.strip() or len(reason)>2000:
        raise ApiError(400,'请选择处理状态并填写原因（最多 2000 字）')
    result=scan(user,space)
    if finding_id not in {f['id'] for f in result['findings']}:
        raise ApiError(409,'问题已消失或依据已变化，请重新巡检')
    def apply(cur):
        _,project=resolve_space(space_id=space)
        cur.execute('SELECT role FROM project_members WHERE project_id=%s AND user_id=%s FOR UPDATE',(project,user))
        role=cur.fetchone()
        if not role or role[0]!='owner':raise ApiError(403,'当前身份无权处理巡检')
        cur.execute('INSERT INTO wiki_lint_decisions(space_id,finding_id,status,reason,operator_id) VALUES (%s,%s,%s,%s,%s) '
                    'ON DUPLICATE KEY UPDATE status=VALUES(status),reason=VALUES(reason),operator_id=VALUES(operator_id)',
                    (space,finding_id,status,reason,user))
        store.record_event(cur,space,user,'处理巡检',release=result['release_id'],reason=reason,
                           details=dict(finding_id=finding_id,status=status))
    store.change(space,result['release_id'],result['release_id'],apply)
    return dict(id=finding_id,status=status)
