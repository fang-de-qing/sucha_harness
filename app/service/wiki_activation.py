"""候选预览及原子切换：模型调用期间不写 RS，也不锁住原发布版。"""
import asyncio
from app.store.mysql_client import query
from app.service.knowledge_db import SELECT_CONTENT,_record,_anchor,project_space,authorize,NotFoundError,ConfirmError
from app.service.member_service import ApiError
from app.service.wiki_manifest import digest

DETAIL=SELECT_CONTENT.replace('SELECT k.*,','SELECT d.content AS original,k.*,')


def project_row(raw, stamp):
    row=_record(raw)
    if raw.get('replaced_by'):
        raise ConfirmError('该记录已被替换，请提交新修订')
    if row['active']:
        raise ConfirmError('该知识已激活')
    text=raw['original'] or ''
    a,b=row['start'],row['end']
    if a is None or b is None:
        span=_anchor(row['content'],text)
        if not span:raise ConfirmError('正文无法定位到来源原文')
        a,b=span
    if not (0<=a<b<=len(text) and text[a:b]==row['content']):
        raise ConfirmError('正文与来源原文区间不一致')
    return dict(row,active=True,status='active',start=a,end=b,updated_at=stamp,created_at=stamp)


async def preview(kid,user,active=True,replace_id=''):
    from app.service import compiled_wiki as wiki
    found=query(DETAIL+'WHERE k.id=%s',(kid,))
    if not found:raise NotFoundError('知识不存在')
    raw=found[0];project=raw['project_id'];authorize(project,user,owner=True)
    space=project_space(project);parent=wiki.store.head(space)
    if kid in wiki.store.deleted(space):raise ConfirmError('该分块已删除，不能重新激活')
    base=wiki.read(space,parent)
    if base:base=dict(base,records=wiki.visible(space,base.get('records',{})))
    blocked=wiki.store.denied(space)
    candidates=dict((base or {}).get('records',{}))
    old=None
    if raw['source_id'] in blocked:raise ConfirmError('来源已撤回')
    stamp=str(query('SELECT NOW(6) AS t')[0]['t'])
    if active:
        new=project_row(raw,stamp)
        if replace_id:
            found_old=query(SELECT_CONTENT+'WHERE k.id=%s AND k.project_id=%s AND k.active=1',(replace_id,project))
            old=_record(found_old[0]) if found_old else None
            if not old or old['source_id'] in blocked or old['topic']!=new['topic'] or kid==replace_id:
                raise ConfirmError('只能替换同项目、同标题的有效旧知识')
            candidates.pop(replace_id,None)
        candidates[kid]=new
    else:
        if replace_id or not raw['active']:raise ConfirmError('无可停用的当前记录')
        candidates.pop(kid,None)
    rows=[candidates[i] for i in sorted(candidates)]
    from uuid import uuid4
    try:
        result=await wiki.prepare(space,rows,base,wiki.compile_book,wiki.folder(space)/'jobs'/uuid4().hex,migrate_policy=False)
    except Exception as exc:
        raise ApiError(503,'Wiki 编译或校验失败，记录状态未改变') from exc
    result.update(fingerprint=digest(rows),activation=dict(id=kid,project=project,topic=raw['title'],knowledge_type=raw['type'],active=bool(active),replace_id=replace_id,
        prior=digest(_record(raw)),replaced_revision=digest(old) if old else None,stamp=stamp,
        prior_stamp=str(raw['updated_at']),
        replaced_stamp=old['updated_at'] if old else None))
    wiki.save_draft(space,result)
    return result


def apply_locked(cur,project,space,result,rows,blocked):
    """在持有发布指针、活动记录与撤回屏障锁的事务中验证并写入。"""
    plan=result['activation'];kid=plan['id']
    if 'baseline' in plan:raise ApiError(409,'请重新生成增量预览')
    if plan['replace_id']:
        cur.execute(SELECT_CONTENT+'WHERE k.id=%s AND k.project_id=%s FOR UPDATE',(plan['replace_id'],project))
        cols=[d[0] for d in cur.description];old=cur.fetchone()
        prior=_record(dict(zip(cols,old))) if old else None
        if not prior or prior['source_id'] in blocked or digest(prior)!=plan['replaced_revision']:
            raise ApiError(409,'被替换依据已改变')
    cur.execute(DETAIL+'WHERE k.id=%s AND k.project_id=%s FOR UPDATE',(kid,project))
    cols=[d[0] for d in cur.description];v=cur.fetchone()
    if not v:raise ApiError(409,'候选已不存在')
    raw=dict(zip(cols,v))
    if raw['source_id'] in blocked or digest(_record(raw))!=plan['prior']:
        raise ApiError(409,'候选已修改或来源已撤回，请重新预览')
    from app.service.compiled_wiki import read, visible, store
    base=read(space,result['parent'])
    if kid in store.deleted(space):raise ApiError(409,'该分块已删除，不能再操作')
    desired=visible(space,(base or {}).get('records',{}))
    if plan['active']:
        new=project_row(raw,plan['stamp'])
        if plan['replace_id']:desired.pop(plan['replace_id'],None)
        desired[kid]=new
    else:
        desired.pop(kid,None)
    if digest([desired[i] for i in sorted(desired)])!=result['fingerprint']:
        raise ApiError(409,'拟发布快照不匹配')
    if plan['active']:
        if plan['replace_id']:
            cur.execute('UPDATE knowledge_contents SET active=0,replaced_by=%s,updated_at=%s WHERE id=%s',(kid,plan['stamp'],plan['replace_id']))
        cur.execute('UPDATE knowledge_contents SET active=1,`start`=%s,`end`=%s,updated_at=%s WHERE id=%s',
                    (new['start'],new['end'],plan['stamp'],kid))
    else:
        cur.execute('UPDATE knowledge_contents SET active=0,updated_at=%s WHERE id=%s',(plan['stamp'],kid))


def activate_now(knowledge_id,operator_id,active,replace_id='',reason=''):
    from app.service.compiled_wiki import publish
    draft=asyncio.run(preview(knowledge_id,operator_id,active,replace_id))
    result=publish(operator_id,draft['space_id'],draft['draft_id'],reason)
    return dict(id=knowledge_id,knowledge_id=knowledge_id,version_id=knowledge_id,active=active,
                project_id=draft['activation']['project'],topic=draft['activation']['topic'],
                knowledge_type=draft['activation']['knowledge_type'],
                release_id=result['draft_id'],compile_cost=result.get('compile_cost',{}),review_status='confirmed' if active else 'inactive',
                message='已激活并发布' if active else '已停用并发布')


def undo_locked(cur,current):
    """回滚原子激活的状态变更；不得复活撤回来源或覆盖后续人工编辑。"""
    plan=current['activation'];space=current['space_id'];kid=plan['id']
    cur.execute('SELECT source_id FROM wiki_revoked_sources WHERE space_id=%s FOR UPDATE',(space,))
    blocked={r[0] for r in cur.fetchall()}
    cur.execute('SELECT active,source_id,updated_at FROM knowledge_contents WHERE id=%s FOR UPDATE',(kid,))
    row=cur.fetchone()
    if not row:raise ApiError(409,'记录已删除，无法安全回滚')
    if row[1] not in blocked:
        if bool(row[0])!=plan['active'] or str(row[2])!=plan['stamp']:
            raise ApiError(409,'记录已变化，不能用旧版本覆盖')
        cur.execute('UPDATE knowledge_contents SET active=%s,updated_at=%s WHERE id=%s',
                    (int(not plan['active']),plan['prior_stamp'],kid))
    old=plan['replace_id']
    if old:
        cur.execute('SELECT source_id,replaced_by,updated_at FROM knowledge_contents WHERE id=%s FOR UPDATE',(old,))
        r=cur.fetchone()
        if not r:raise ApiError(409,'旧记录已删除，无法回滚')
        if r[0] not in blocked:
            if r[1]!=kid or str(r[2])!=plan['stamp']:raise ApiError(409,'旧记录已变化，不能恢复')
            cur.execute('UPDATE knowledge_contents SET active=1,replaced_by=NULL,updated_at=%s WHERE id=%s',
                        (plan['replaced_stamp'],old))
