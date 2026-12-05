"""精简知识内容：八字段存储，按项目角色审核激活，不维护版本或生效区间。"""
from datetime import date
from app.service.member_service import ApiError,projects_of_user,get_role
from app.store.mysql_client import mysql_conn,query
from app.model.limits import MAX_KNOWLEDGE_CHARS

class NotFoundError(Exception):pass
class ConfirmError(Exception):pass



def project_space(project):
    return 'space_team_public' if project=='general' else 'space_'+(project[5:] if project.startswith('proj_') else project)


def authorize(project,user,owner=False):
    if not user:raise ApiError(401,'需要身份')
    role=get_role(project,user)
    if role is None or (owner and role!='owner'):raise ApiError(403,'无该项目操作权限')


def _record(row):
    """仅为旧问答契约派生兼容键；这些不是数据库字段，也不代表历史版本。"""
    pid=row['project_id'];sid=project_space(pid)
    return dict(id=row['id'],project=pid,scope='general' if pid=='general' else 'project_specific',
                topic=row['title'],content=row['content'],knowledge_type=row['type'],
                source_id=row['source_id'],source_revision_id=row['source_id'],source=row['name'],source_type=row['source_type'],
                document_generated_at=str(row['generated_at'] or ''),updated_at=str(row['updated_at']),
                active=bool(row['active']),status='active' if row['active'] else 'pending',
                start=row.get('start'),end=row.get('end'),section_path=row.get('section_path'),
                space_id=sid,version='',supersedes='',effective_date='',effective_to='',
                created_at=str(row['updated_at']),confirmed_by='',confirmed_at='',tags=[],
                applicability_type='team_general' if pid=='general' else 'single_project',
                applicable_project_id='' if pid=='general' else pid)


SELECT_CONTENT='SELECT k.*,d.name,d.source_type,d.generated_at FROM knowledge_contents k JOIN source_documents d ON d.source_id=k.source_id '


def _anchor(content: str, source_text: str) -> tuple[int, int] | None:
    """正文必须是来源原文的连续切片（左闭右开），返回锚点；找不到返回 None。
    这是 P0 引用一致性的核心：人工整理稿可以改表述，但事实值脱离原文不得发布。"""
    if not source_text or not content:
        return None
    pos = source_text.find(content)
    return (pos, pos + len(content)) if pos >= 0 else None


def load_rs_items(user_id,as_of_date=''):
    """只加载当前激活知识；日期参数仅保留内部签名兼容，不提供历史回放。"""
    projects=projects_of_user(user_id) if user_id else {}
    if not projects:return []
    marks=','.join(['%s']*len(projects))
    rows=query(SELECT_CONTENT+f'WHERE k.active=1 AND k.project_id IN ({marks}) ORDER BY k.updated_at DESC,k.id',tuple(projects))
    return [_record(r) for r in rows]


def load_retrievable_items(user_id,as_of_date=''):
    """问答只使用已发布且未删除的分块，所有检索后端使用同一访问边界。"""
    from app.service.compiled_wiki import published
    from app.service.wiki_release_store import denied, deleted
    items = []
    for project in projects_of_user(user_id) if user_id else ():
        space = project_space(project)
        release = published(user_id, space)
        if release:
            revoked = denied(space)
            gone = deleted(space)
            items.extend(r for r in release['records'].values()
                         if r['source_id'] not in revoked and r['id'] not in gone)
    return items


def load_pending_related(user_id,project_id,question):
    """完整返回授权空间中标题或正文命中关键词的未激活记录；不作为正式证据。"""
    from app.capability.retriever import tokenize
    projects=projects_of_user(user_id) if user_id else {}
    if not projects or project_id not in projects or not project_id:return []
    if not question:return []
    words=tokenize(question)
    # 去掉项目名（中文别名与英文 ID）、疑问词等背景词，避免"甲项目"把每条都命中。
    from app.service.space_service import list_spaces_for_user
    noise=[project_id,'proj_','项目','当前','现在','多少','请问','是什么','的','是多少']
    try:
        for s in list_spaces_for_user(user_id):
            if s.get('project_id')==project_id and s.get('name'):
                noise.append(s['name'])
    except Exception:
        pass
    for name in noise:
        words-=tokenize(name)
    if not words:return []
    space = project_space(project_id)
    rows=query(SELECT_CONTENT+'WHERE k.active=0 AND k.project_id=%s AND NOT EXISTS '
               '(SELECT 1 FROM wiki_revoked_sources x WHERE x.space_id=%s '
               'AND x.source_id COLLATE utf8mb4_unicode_ci=k.source_id) AND NOT EXISTS '
               '(SELECT 1 FROM wiki_deleted_blocks b WHERE b.space_id=%s AND b.block_id=k.id) '
               'ORDER BY k.updated_at DESC,k.id',(project_id,space,space))
    gone = __import__('app.service.wiki_release_store', fromlist=['deleted']).deleted(space)
    out=[]
    for row in rows:
        # 防御：即便上游 SQL 过滤失守，也不把生效知识、别项目或已删除分块当候选展示。
        if row.get('active') or row.get('project_id') != project_id or row['id'] in gone:
            continue
        item=_record(row)
        hits=words & (tokenize(item['topic']) | tokenize(item['content']))
        if hits:
            item['matched_keywords']=sorted(hits)
            item['replaced_by']=row.get('replaced_by')
            item['status']='replaced' if item['replaced_by'] else 'pending'
            item['published_at']=item.get('document_generated_at') or ''
            out.append(item)
    return out


def set_activation(*,knowledge_id,operator_id,active,replace_id='',reason=''):
    from app.service.wiki_activation import activate_now
    return activate_now(knowledge_id,operator_id,active,replace_id,reason)


def confirm_version(*,version_id,confirmer_id,effective_from='',supersedes_version_id='',knowledge_type='',**kwargs):
    if effective_from and effective_from!=date.today().isoformat():
        raise ApiError(400,'精简版仅支持立即激活，不再支持指定生效日期')
    if kwargs.get('tag_ids') or kwargs.get('applicability_type') or kwargs.get('applicable_project_id'):
        raise ApiError(400,'精简版不再提供标签和独立适用范围，请使用项目归属')
    if knowledge_type:
        from app.service.space_service import KNOWLEDGE_TYPES
        if knowledge_type not in KNOWLEDGE_TYPES:raise ApiError(400,'未知知识类型')
        # 类别变更通过编辑接口完成，避免激活失败留下半次修改。
        rows=query('SELECT type FROM knowledge_contents WHERE id=%s',(version_id,))
        if rows and rows[0]['type']!=knowledge_type:raise ApiError(400,'请先通过编辑接口修改知识类型')
    return set_activation(knowledge_id=version_id,operator_id=confirmer_id,active=True,replace_id=supersedes_version_id)


def list_review_items(*,project_id='',space_id='',viewer_id=''):
    from app.service.space_service import resolve_space
    space,project=resolve_space(space_id=space_id,project_id=project_id)
    authorize(project,viewer_id)
    rows=query(SELECT_CONTENT+'WHERE k.project_id=%s AND NOT EXISTS '
               '(SELECT 1 FROM wiki_deleted_blocks b WHERE b.space_id=%s AND b.block_id=k.id) '
               'ORDER BY k.updated_at DESC,k.id',(project,space['space_id']))
    out=[]
    for r in rows:
        out.append(dict(id=r['id'],version_id=r['id'],knowledge_id=r['id'],title=r['title'],topic=r['title'],
                        content=r['content'],type=r['type'],knowledge_type=r['type'],project_id=project,source_id=r['source_id'],
                        source_type=r['source_type'],source_locator=r['name'],source_revision_id=r['source_id'],
                        generated_at=str(r['generated_at'] or ''),updated_at=str(r['updated_at']),
                        active=bool(r['active']),chars=len(r['content']),review_status='confirmed' if r['active'] else ('replaced' if r.get('replaced_by') else 'candidate'),replaced_by=r.get('replaced_by')))
    return dict(space=space,items=out,candidates=[r for r in out if not r['active'] and not r['replaced_by']],confirmed=[r for r in out if r['active']])


def edit_knowledge(*,knowledge_id,operator_id,title,content,knowledge_type):
    from app.service.space_service import KNOWLEDGE_TYPES
    if not title.strip() or len(title)>255 or not content.strip() or len(content)>MAX_KNOWLEDGE_CHARS:
        raise ApiError(400,f'标题或正文长度不合法：正文最多 {MAX_KNOWLEDGE_CHARS} 字符')
    if knowledge_type not in KNOWLEDGE_TYPES:raise ApiError(400,'未知知识类型')
    rows=query('SELECT project_id,source_id,active FROM knowledge_contents WHERE id=%s',(knowledge_id,))
    if not rows:raise NotFoundError('知识不存在')
    authorize(rows[0]['project_id'],operator_id,owner=True)
    if rows[0]['active']:
        raise ApiError(409,'已激活知识不能直接编辑，请先取消激活或提交新候选')
    from app.service.wiki_release_store import deleted as deleted_blocks
    if knowledge_id in deleted_blocks(project_space(rows[0]['project_id'])):
        raise ApiError(409,'该分块已删除，不能编辑')
    from app.service.source_lifecycle import source_lock
    with source_lock('',rows[0]['source_id']):
        # P0 引用一致性：编辑允许保存为未激活（保留"编辑需重审"语义），
        # 但只有新正文仍是原文连续切片时才刷新锚点；否则保留旧锚点，
        # 使 set_activation 的校验必然失败——旧来源不能成为新事实的证据。
        src=query('SELECT content FROM source_documents WHERE source_id=%s',(rows[0]['source_id'],))
        body=content.strip()
        anchor=_anchor(body,src[0]['content']) if src else None
        with mysql_conn() as conn:
            with conn.cursor() as cur:
                if anchor:
                    cur.execute('UPDATE knowledge_contents SET title=%s,content=%s,type=%s,active=0,'
                                '`start`=%s,`end`=%s,updated_at=NOW(6) WHERE id=%s',
                                (title.strip(),body,knowledge_type,anchor[0],anchor[1],knowledge_id))
                else:
                    cur.execute('UPDATE knowledge_contents SET title=%s,content=%s,type=%s,active=0,'
                                'updated_at=NOW(6) WHERE id=%s',
                                (title.strip(),body,knowledge_type,knowledge_id))
    return dict(id=knowledge_id,active=False,message='内容已更新，需负责人重新确认激活')


def list_space_history(*,space_id,viewer_id):
    raise ApiError(410,'精简版不再维护版本历史，请查看当前知识列表')


