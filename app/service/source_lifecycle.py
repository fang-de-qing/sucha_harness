"""来源文档：一份文档对应多条知识，项目权限由关联知识决定。"""
import hashlib
from contextlib import contextmanager
from app.store.mysql_client import mysql_conn,query
from app.service.member_service import ApiError
from app.service.knowledge_db import authorize
from app.service.space_service import resolve_space

@contextmanager
def source_lock(space_id,key):
    name='source:'+hashlib.sha256(key.encode()).hexdigest()[:48]
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT GET_LOCK(%s,10)',(name,))
            if cur.fetchone()[0]!=1:raise ApiError(503,'来源正在处理，请稍后重试')
            try:yield
            finally:cur.execute('SELECT RELEASE_LOCK(%s)',(name,))


def list_documents(*,project_id,viewer_id):
    authorize(project_id,viewer_id)
    rows=query('SELECT DISTINCT d.source_id,d.name,d.generated_at,d.source_type FROM source_documents d '
               'JOIN knowledge_contents k ON k.source_id=d.source_id WHERE k.project_id=%s ORDER BY d.generated_at DESC,d.source_id',(project_id,))
    return [{**r,'generated_at':str(r['generated_at']) if r['generated_at'] else None} for r in rows]


def read_document(*,source_id,viewer_id):
    from app.service.member_service import projects_of_user
    projects=projects_of_user(viewer_id) if viewer_id else {}
    if not viewer_id:raise ApiError(401,'需要身份')
    if not projects:raise ApiError(403,'无文档阅读权限')
    marks=','.join(['%s']*len(projects))
    rows=query('SELECT DISTINCT d.* FROM source_documents d JOIN knowledge_contents k ON k.source_id=d.source_id '
               f'WHERE d.source_id=%s AND k.project_id IN ({marks})',(source_id,*projects))
    if not rows:raise ApiError(404,'文档不存在或不可读')
    row=rows[0];row['generated_at']=str(row['generated_at']) if row['generated_at'] else None
    return row


def withdraw_by_revision(*,operator_id,space_id,revision_id):
    _,project=resolve_space(space_id=space_id)
    authorize(project,operator_id,owner=True)
    with source_lock('',revision_id):
        with mysql_conn() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT id FROM knowledge_contents WHERE source_id=%s AND project_id=%s FOR UPDATE',(revision_id,project))
                if not cur.fetchall():raise ApiError(404,'来源不存在或不属于该项目')
                cur.execute('UPDATE knowledge_contents SET active=0 WHERE source_id=%s AND project_id=%s AND active=1',(revision_id,project))
                count=cur.rowcount
                cur.execute('INSERT IGNORE INTO wiki_revoked_sources(space_id,source_id) VALUES(%s,%s)',(space_id,revision_id))
                from app.service.wiki_release_store import record_event
                record_event(cur,space_id,operator_id,'撤回来源',details=dict(source_id=revision_id))
    return dict(source_id=revision_id,deactivated_knowledge=count,message='已停用该来源在本项目的知识，原文保留')


def withdraw_source(*,operator_id,space_id,source_type='',source_id='',source_name=''):
    _,project=resolve_space(space_id=space_id);authorize(project,operator_id,owner=True)
    if source_id:return withdraw_by_revision(operator_id=operator_id,space_id=space_id,revision_id=source_id)
    rows=query('SELECT DISTINCT d.source_id FROM source_documents d JOIN knowledge_contents k ON k.source_id=d.source_id '
               'WHERE k.project_id=%s AND d.name=%s AND d.source_type=%s',(project,source_name,source_type))
    if len(rows)!=1:raise ApiError(400,'请使用明确的来源 ID，不能按同名文档猜测')
    return withdraw_by_revision(operator_id=operator_id,space_id=space_id,revision_id=rows[0]['source_id'])


def impacted_topics(*,viewer_id,space_id,source_type='',source_id='',source_name='',revision_id=''):
    _,project=resolve_space(space_id=space_id);authorize(project,viewer_id)
    sid=revision_id or source_id
    if sid:condition='d.source_id=%s';params=(project,sid)
    elif source_name:
        condition='d.name=%s';params=(project,source_name)
        if source_type:condition+=' AND d.source_type=%s';params+= (source_type,)
    else:raise ApiError(400,'请提供来源 ID 或完整文档名称')
    rows=query('SELECT k.*,d.name FROM knowledge_contents k JOIN source_documents d ON d.source_id=k.source_id '
               'WHERE k.project_id=%s AND '+condition,params)
    ids={r['source_id'] for r in rows}
    if len(ids)>1:return dict(ambiguous=True,revisions=[])
    revisions=[]
    for sid in ids:
        group=[r for r in rows if r['source_id']==sid]
        revisions.append(dict(revision_id=sid,source_id=sid,active_count=sum(bool(r['active']) for r in group),
          topics=[dict(topic=r['title'],version_id=r['id'],knowledge_id=r['id'],version_no=None,
                       active=bool(r['active']),review_status='active' if r['active'] else 'inactive',source_locator=r['name'],
                       effective_from='',effective_to='') for r in group]))
    return dict(space_id=space_id,revision_count=len(revisions),topic_count=len({r['title'] for r in rows}),revisions=revisions)


def update_generated_time(*,source_id,operator_id,generated_at):
    if not operator_id:raise ApiError(401,'需要身份')
    projects=query('SELECT DISTINCT project_id FROM knowledge_contents WHERE source_id=%s',(source_id,))
    if not projects:raise ApiError(404,'文档不存在或没有关联知识')
    for row in projects:authorize(row['project_id'],operator_id,owner=True)
    if generated_at.tzinfo:
        from zoneinfo import ZoneInfo
        generated_at=generated_at.astimezone(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
    generated_at=generated_at.replace(microsecond=0)
    with source_lock('',source_id):
        with mysql_conn() as conn:
            with conn.cursor() as cur:cur.execute('UPDATE source_documents SET generated_at=%s WHERE source_id=%s',(generated_at,source_id))
    return dict(source_id=source_id,generated_at=str(generated_at))
