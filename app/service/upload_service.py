"""来源文档独立入库；切分出的知识默认未激活，负责人显式确认。"""
import json
from datetime import datetime
from uuid import uuid4
from app.store.mysql_client import query,mysql_conn
from app.service.member_service import ApiError
from app.service.space_service import KNOWLEDGE_TYPES,resolve_space,can_write_candidate
from app.service.ingest_service import SOURCE_TYPES,split_to_chunks,candidate_kind,_MAX_CONTENT,_KNOWLEDGE_MAX
from app.service.source_lifecycle import source_lock


def upload_material(*,operator_id,project_id='',topic,source_type,content,source_name='',source_id='',generated_at=None,
                    space_id='',knowledge_type='uncategorized',effective_date=''):
    if not operator_id:raise ApiError(401,'需要身份')
    space,project=resolve_space(space_id=space_id,project_id=project_id)
    if not can_write_candidate(space,operator_id):raise ApiError(403,'无该项目写入资格')
    if source_type not in SOURCE_TYPES or knowledge_type not in KNOWLEDGE_TYPES:raise ApiError(400,'未知知识类型或来源类型')
    if not topic.strip() or len(topic)>255:raise ApiError(400,'知识标题需为 1—255 字符')
    if not source_name.strip() or len(source_name)>255:raise ApiError(400,'请填写来源文档名称，最多 255 字符')
    if not content.strip() or len(content)>_MAX_CONTENT:raise ApiError(400,f'文档正文不能为空且最多 {_MAX_CONTENT} 字符')
    if effective_date:raise ApiError(400,'不再支持生效日期，请填写文档生成时间 generated_at')
    if generated_at is None:raise ApiError(400,'请填写文档实际生成时间，不能使用入库时间代替')
    try:
        when=datetime.fromisoformat(generated_at) if isinstance(generated_at,str) else generated_at
        if not isinstance(when,datetime):raise ValueError()
        if when.tzinfo:
            from zoneinfo import ZoneInfo
            when=when.astimezone(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
    except (ValueError,TypeError):raise ApiError(400,'文档生成时间格式不正确') from None
    when=when.replace(microsecond=0)
    sid=source_id.strip() or 'rev-'+uuid4().hex[:12]
    if not 1<=len(sid)<=64:raise ApiError(400,'来源 ID 最多 64 字符')
    chunks=split_to_chunks(source_type,content)
    if not chunks:raise ApiError(400,'文档未产生可用知识片段')
    if any(len(c['text'])>_KNOWLEDGE_MAX for c in chunks):raise ApiError(500,'切分异常：单条知识正文超过上限')
    with source_lock('',sid):
        with mysql_conn() as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT name,generated_at,source_type,content FROM source_documents WHERE source_id=%s FOR UPDATE',(sid,))
                old=cur.fetchone()
                if old:
                    cur.execute('SELECT DISTINCT project_id FROM knowledge_contents WHERE source_id=%s',(sid,))
                    projects={r[0] for r in cur.fetchall()}
                    if projects!={project}:raise ApiError(409,'来源 ID 已被使用，请使用新的来源 ID')
                    if old!=(source_name.strip(),when,source_type,content):
                        raise ApiError(409,'该来源 ID 已对应另一份文档或时间，请为新文档使用新的来源 ID')
                    return dict(created=[],count=0,duplicate=True,source_id=sid,revision_id=sid,space_id=space['space_id'])
                cur.execute('INSERT INTO source_documents(source_id,name,generated_at,source_type,content) VALUES(%s,%s,%s,%s,%s)',
                            (sid,source_name.strip(),when,source_type,content))
                details=[]
                for chunk in chunks:
                    kid='V-'+uuid4().hex[:8];kind=candidate_kind(knowledge_type,chunk.get('section_path',[]))
                    # 位置落库：正文始终是原文连续切片，start/end 左闭右开，可回指 source_documents.content。
                    # effective_from 留空——候选不自动生效，生效日由负责人确认时填写。
                    cur.execute('INSERT INTO knowledge_contents'
                                '(id,title,content,type,project_id,source_id,`start`,`end`,section_path,active) '
                                'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,0)',
                                (kid,topic.strip(),chunk['text'],kind,project,sid,
                                 chunk['start'],chunk['end'],
                                 json.dumps(chunk.get('section_path',[]),ensure_ascii=False)))
                    details.append(dict(id=kid,version_id=kid,knowledge_type=kind,length=len(chunk['text']),
                                        start=chunk['start'],end=chunk['end'],
                                        section_path=chunk.get('section_path',[]),active=False))
    return dict(created=[r['id'] for r in details],detail=details,count=len(details),source_id=sid,revision_id=sid,
                project_id=project,space_id=space['space_id'],review_status='candidate',active=False,
                note='文档已保存；知识待项目负责人确认激活')
