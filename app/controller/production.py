"""受限部署入口。演示页面、身份切换、任意文件与运维写接口均不挂载。"""
import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore
from fastapi import FastAPI,HTTPException,Request
from fastapi.responses import JSONResponse
from app.config.settings import settings
from app.model.dto import ChatDTO
from app.service.telemetry import measure,summary

BODY_LIMIT=16*1024
SLOTS=8
log=logging.getLogger('uvicorn.error')


def principals(path):
    data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data,dict) or not data or not all(isinstance(k,str) and re.fullmatch('[a-f0-9]{64}',k)
        and isinstance(v,str) and re.fullmatch(r'[\w-]{1,64}',v) for k,v in data.items()):
        raise ValueError('身份文件必须是非空的令牌摘要到成员标识映射')
    return data


class Limits:
    """按实际收到的字节限流（含分段请求）；在解析 JSON 或调用工具前执行。"""
    def __init__(self,app):
        self.app=app
        self.slots=BoundedSemaphore(SLOTS)
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':
            return await self.app(scope,receive,send)
        status=500
        headers_dict = {k.decode('latin1').lower(): v.decode('latin1') for k, v in scope.get('headers', [])}
        with measure(conversation_key=headers_dict.get('x-conversation-key', ''),
                     prev_trace_id=headers_dict.get('x-prev-trace-id', ''),
                     mode=__import__("app.config.rollout", fromlist=["mode"]).mode(),
                     route=scope['path']) as meter:
            async def traced(message):
                nonlocal status
                if message['type']=='http.response.start':
                    status=message['status']
                    message=dict(message,headers=[*message.get('headers',[]),(b'x-trace-id',meter['trace_id'].encode()),(b'cache-control',b'no-store')])
                await send(message)
            try:
                await self._dispatch(scope,receive,traced)
            finally:
                route=scope['path'] if scope['path'] in ('/api/chat','/api/spaces','/readyz','/livez') else '其他'
                log.info(json.dumps(dict(事件='请求完成',路由=route,状态码=status,**summary(meter)),ensure_ascii=False))

    async def _dispatch(self,scope,receive,send):
        async def fail(status,msg):
            await JSONResponse({'error':msg},status_code=status)(scope,receive,send)
        public=scope['path'] in ('/livez','/readyz')
        headers=scope['headers']
        if not public:
            if any(k==b'x-user-id' for k,_ in headers):
                return await fail(403,'部署入口不接受自报身份')
            tokens=[v for k,v in headers if k==b'authorization']
            if len(tokens)!=1 or not tokens[0].startswith(b'Bearer ') or len(tokens[0])>512:
                return await fail(401,'需要访问令牌')
            digest=hashlib.sha256(tokens[0][7:]).hexdigest()
            owner=scope['app'].state.principals.get(digest)
            if not owner:return await fail(401,'无效令牌')
            scope.setdefault('state',{})['principal']=owner
        if not self.slots.acquire(blocking=False):return await fail(429,'请求繁忙，请稍后重试')
        try:
            body=bytearray()
            try:
                async with asyncio.timeout(10):
                    while True:
                        part=await receive()
                        if part['type']=='http.disconnect':return
                        if len(body)+len(part.get('body',b''))>BODY_LIMIT:return await fail(413,'请求体超限')
                        body.extend(part.get('body',b''))
                        if not part.get('more_body'):break
            except TimeoutError:
                return await fail(408,'读取请求超时')
            delivered=False
            async def replay():
                nonlocal delivered
                if delivered:return await receive()
                delivered=True
                return {'type':'http.request','body':bytes(body),'more_body':False}
            await self.app(scope,replay,send)
        finally:
            self.slots.release()


@asynccontextmanager
async def lifespan(app):
    app.state.principals=principals(os.environ['AGENT_PRINCIPALS_FILE'])
    yield

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(Limits)

@app.get('/livez')
def live():
    return {'status':'live'}

@app.get('/readyz')
def ready():
    try:
        from app.store.mysql_client import query
        if not settings.mysql.configured:raise ValueError()
        from app.service.compiled_wiki import folder
        for row in query('SELECT space_id,release_id FROM wiki_release_heads WHERE release_id IS NOT NULL'):
            if not (folder(row['space_id'])/'versions'/(row['release_id']+'.json')).is_file():
                raise ValueError('发布文件缺失')
        with tempfile.TemporaryFile(dir=settings.paths.runs_dir):pass
    except Exception:
        return JSONResponse({'status':'not_ready'},status_code=503)
    return {'status':'ready'}

@app.get('/api/spaces')
def spaces(request:Request):
    from app.service.space_service import list_spaces_for_user
    return {'spaces':list_spaces_for_user(request.state.principal)}

@app.post('/api/chat')
async def chat(dto:ChatDTO,request:Request):
    from app.controller.server import chat as business
    result=await business(dto,x_user_id=request.state.principal)
    # 在线多轮验收要能从 HTTP 回包核对：原话/还原问题、选中技能与来源、
    # 请求/选区/目标空间、逐侧证据与裁决、会话与轨迹定位符。
    # 只放标识与枚举，不放私有正文（evidence 的完整正文仍由原入口控制）。
    fields = ('reply','evidence_ids','clarify_reason','verdict','rounds','confirmation_id',
              'clarification_choices','interaction','pending_related','publication_status',
              'space_ids','compare_targets','compare_unselected',
              'question','resolved_question','raw_question','skill','intent','plan_source',
              'plan_target_space_ids','plan_target_projects','plan_focus_refs',
              'session_inherited','project_via_llm','run_id')
    return {k:v for k,v in result.items() if k in fields}
