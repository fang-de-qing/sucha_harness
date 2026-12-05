"""统一审核：负责人对候选知识做通过（激活）或驳回（删除）。

设计边界：
- 权限只认项目角色——成员一律 403，无权审核；身份来自服务端 X-User-Id。
- 通过：复用 set_activation（含来源锚点一致性校验），可同时停用同项目同标题的旧激活知识，避免并存冲突。
- 驳回：物理删除该候选知识；同一来源不再被任何知识引用时才删来源文档，避免留孤儿或误删仍在用的原文。
- 反馈类候选被驳回时，同步把 feedback 事件标记 rejected，前端能看到处理痕迹。
"""
from app.service.member_service import ApiError
from app.service.knowledge_db import authorize, set_activation, ConfirmError, NotFoundError
from app.store.mysql_client import mysql_conn, query
from app.service.source_lifecycle import source_lock


def _same_title_active(project, title, exclude_id):
    rows = query(
        'SELECT id FROM knowledge_contents WHERE project_id=%s AND title=%s AND active=1 AND id<>%s',
        (project, title, exclude_id))
    return [r['id'] for r in rows]


def approve(knowledge_id, operator_id, replace_id=''):
    """通过候选：默认独立激活；只有负责人明确指定才替换旧知识。"""
    rows = query('SELECT project_id,title,active FROM knowledge_contents WHERE id=%s', (knowledge_id,))
    if not rows:
        raise NotFoundError('知识不存在')
    row = rows[0]
    authorize(row['project_id'], operator_id, owner=True)
    if row['active']:
        raise ApiError(409, '该知识已激活，无需重复通过')
    rid = (replace_id or '').strip()
    if rid:
        olds = _same_title_active(row['project_id'], row['title'], knowledge_id)
        if rid not in olds:
            raise ApiError(409, '只能替换同项目、同标题的激活知识')
    result = set_activation(knowledge_id=knowledge_id, operator_id=operator_id,
                            active=True, replace_id=rid)
    result['decision'] = 'approved'
    result['replaced_id'] = rid or None
    return result


def reject(knowledge_id, operator_id):
    """驳回候选：走分块删除路径，保留来源原文，写入永久删除屏障。"""
    from app.service.wiki_deletion import delete_pending
    result = delete_pending(knowledge_id, operator_id)
    result['decision'] = 'rejected'
    return result


def _mark_feedback_rejected(source_id, operator_id):
    """反馈事件按 source_id 反查；删库失败不影响标记，标记失败也不回滚删库。"""
    import json
    from datetime import datetime, timezone
    from app.service.feedback_store import ROOT
    if not ROOT.exists():
        return
    for path in ROOT.glob('*.json'):
        try:
            event = json.loads(path.read_text(encoding='utf-8'))
            if event.get('source_id') != source_id:
                continue
            event.update(status='rejected', rejected_by=operator_id,
                         reviewed_at=datetime.now(timezone.utc).isoformat())
            path.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            import logging
            logging.getLogger(__name__).exception('反馈驳回标记失败 %s', path.name)
