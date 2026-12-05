"""精简知识工作台：项目成员授权、独立来源文档、知识审核激活与引用问答。"""

from __future__ import annotations

import json
import logging
import os
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from uuid import uuid4
from pydantic import BaseModel, Field
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse

from app.agent.workflow.pipeline import ask
from app.config.settings import backend_label
from app.config.provenance import fingerprint as _fingerprint, release_fingerprint as _release_fingerprint
from app.model.dto import ChatDTO, ConfirmDTO, MemberDTO, UploadDTO, WithdrawDTO, ActivationDTO, KnowledgeEditDTO, DocumentTimeDTO, ReviewDecisionDTO
from app.store.mysql_client import MysqlUnavailable
from app.service.knowledge_db import ConfirmError, NotFoundError, confirm_version, list_review_items
from app.service.member_service import ApiError, add_member, list_members, remove_member
from app.service.space_service import list_spaces_for_user
from app.service.upload_service import upload_material

logger = logging.getLogger(__name__)


ROOT = Path(__file__).resolve().parent.parent.parent
INDEX = ROOT / "web" / "index.html"
PORT = int(os.getenv("CHAT_PORT", "8765"))

app = FastAPI(title="team-knowledge chat", docs_url="/docs", redoc_url=None)

# 现场版本核对：进程启动时固化一次指纹，暴露"这个进程到底加载了哪版代码"。
# 必须在 import 期算一次（不是每次请求实时算），否则改了磁盘代码还没重启时，
# 健康接口会误报成新版本，掩盖"在用服务是旧进程"这个现场问题。
# 只返回摘要与布尔，不含凭据、环境变量值或请求正文。
def _boot_fingerprints() -> dict[str, str]:
    try:
        return {
            "runtime_fingerprint": _fingerprint(),
            "release_fingerprint": _release_fingerprint(),
            "boot_time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    except Exception:  # 指纹失败不能阻塞启动，但要如实标注未知
        return {"runtime_fingerprint": "unavailable",
                "release_fingerprint": "unavailable",
                "boot_time": datetime.now(timezone.utc).isoformat(timespec="seconds")}


_BOOT = _boot_fingerprints()

# 启动时输出实际生效的放量/证据补全模式（方案第 3 节）：只记枚举与开关，
# 不记凭据或请求正文。便于部署时核对生产是否仍处于 baseline（补证禁用）。
try:
    from app.config.rollout import active_mode_report as _active_mode
    logger.info("harness modes: %s", json.dumps(_active_mode(), ensure_ascii=False))
except Exception:  # 观测不能阻塞启动
    pass


@app.get('/api/wiki/{space_id}/operations')
def wiki_operations(space_id: str, x_user_id: str = Header(default='')):
    from app.service.wiki_release_store import operations
    try:
        return JSONResponse(operations(_identity(x_user_id), space_id), headers={'Cache-Control': 'no-store'})
    except ApiError as exc:
        return _api_error(exc)

class SavedAnswerDTO(BaseModel):
    run_id: str = Field(min_length=1,max_length=120)
    title: str = Field(min_length=1,max_length=255)

class WikiDecisionDTO(BaseModel):
    approve: bool
    reason: str = Field(default='',max_length=2000)

@app.post('/api/wiki/{space_id}/answers')
def save_wiki_answer(space_id: str, body: SavedAnswerDTO, x_user_id: str = Header(default='')):
    from app.service.wiki_answers import save_answer
    try:return save_answer(_identity(x_user_id),space_id,body.run_id,body.title)
    except ApiError as exc:return _api_error(exc)

@app.get('/api/wiki/{space_id}/answers')
def list_wiki_answers(space_id: str, x_user_id: str = Header(default='')):
    from app.service.wiki_answers import list_answers
    try:return JSONResponse(list_answers(_identity(x_user_id),space_id),headers={'Cache-Control':'no-store'})
    except ApiError as exc:return _api_error(exc)

@app.post('/api/wiki/{space_id}/answers/{topic_id}/decision')
def decide_wiki_answer(space_id: str, topic_id: str, body: WikiDecisionDTO, x_user_id: str = Header(default='')):
    from app.service.wiki_answers import decide
    try:return decide(_identity(x_user_id),space_id,topic_id,body.approve,body.reason)
    except ApiError as exc:return _api_error(exc)

class LintDecisionDTO(BaseModel):
    status: str = Field(max_length=16)
    reason: str = Field(min_length=1,max_length=2000)

@app.post('/api/wiki/{space_id}/lint')
def scan_wiki(space_id: str, x_user_id: str = Header(default='')):
    from app.service.wiki_lint import scan
    try:return JSONResponse(scan(_identity(x_user_id),space_id,record=True),headers={'Cache-Control':'no-store'})
    except ApiError as exc:return _api_error(exc)

@app.post('/api/wiki/{space_id}/lint/{finding_id}/decision')
def lint_decision(space_id: str,finding_id: str,body: LintDecisionDTO,x_user_id: str = Header(default='')):
    from app.service.wiki_lint import decide
    try:return decide(_identity(x_user_id),space_id,finding_id,body.status,body.reason)
    except ApiError as exc:return _api_error(exc)

from app.model.dto import FeedbackDTO, FeedbackResolutionDTO

@app.get("/api/projects/{project_id}/feedback")
def feedback_list(project_id: str, x_user_id: str = Header(default="")):
    from app.service.feedback_store import list_feedback
    try:
        return list_feedback(_identity(x_user_id), project_id)
    except ApiError as exc:
        return _api_error(exc)

@app.post("/api/feedback")
def submit_feedback(dto: FeedbackDTO, x_user_id: str = Header(default="")):
    from app.service.feedback_store import submit
    try:
        return submit(_identity(x_user_id), dto.run_id, dto.note)
    except ApiError as exc:
        return _api_error(exc)

@app.post("/api/feedback/{feedback_id}/resolve")
def resolve_feedback(feedback_id: str, dto: FeedbackResolutionDTO, x_user_id: str = Header(default="")):
    from app.service.feedback_store import resolve
    try:
        return resolve(_identity(x_user_id), feedback_id, dto.knowledge_id, dto.regression_run_id)
    except ApiError as exc:
        return _api_error(exc)

@app.post("/api/feedback/{feedback_id}/regress")
async def regress_feedback(feedback_id: str, x_user_id: str = Header(default="")):
    from app.service.feedback_store import regress
    try:
        return await regress(_identity(x_user_id), feedback_id)
    except ApiError as exc:
        return _api_error(exc)





@app.exception_handler(HTTPException)
@app.exception_handler(RequestValidationError)
async def unify_error_format(request: Request, exc: Any) -> JSONResponse:
    """所有错误统一成 {"error": ...}，与 service 层 ApiError 的格式对齐。

    HTTPException 的 detail 是字符串就用它；校验错误(422)取第一条、前缀标明字段。
    """
    if isinstance(exc, RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
        msg = f"{loc}: {first.get('msg', '参数校验失败')}" if loc else str(first.get("msg", "参数校验失败"))
        return JSONResponse(status_code=422, content={"error": msg, "status": 422})
    detail = exc.detail if isinstance(exc.detail, str) else "请求失败"
    return JSONResponse(status_code=exc.status_code, content={"error": detail, "status": exc.status_code})


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
    """兜底：未被捕获的异常也统一成 {"error","status"}，不再返回 FastAPI 默认英文 detail。

    500 的可诊断性：响应带异常类名（前端展示），完整堆栈打印到服务端控制台日志。
    """
    traceback.print_exc()  # 服务端日志保留完整堆栈，供定位
    cls = exc.__class__.__name__
    return JSONResponse(
        status_code=500,
        content={"error": f"服务内部错误（{cls}）：请对照服务端日志定位", "status": 500},
    )


# DTO 定义在 app/model/dto.py（对外结构与内部契约分离，同 my-harness）


def _identity(x_user_id: str) -> str:
    """服务端可信上下文：操作人身份由 X-User-Id 头提供，绝不从正文推断。"""
    return (x_user_id or "").strip()


def _api_error(exc: ApiError) -> JSONResponse:
    """统一业务错误格式：error 文案 + status，前端据此渲染状态码与恢复提示。"""
    return JSONResponse(status_code=exc.status, content={"error": exc.message, "status": exc.status})


# ---------- GET ----------

@app.get("/", response_class=HTMLResponse)
def index() -> Any:
    if not INDEX.exists():
        raise HTTPException(status_code=500, detail="web/index.html 不存在")
    # 页面版本标识：把进程启动时指纹写进响应头，防止"新后端配旧缓存页面"。
    # 浏览器可用 curl -I 或 DevTools Network 与 /api/health 对照。
    return HTMLResponse(INDEX.read_text(encoding="utf-8"),
                        headers={"X-App-Version": _BOOT["runtime_fingerprint"][:12],
                                 "Cache-Control": "no-store"})


@app.get("/api/health")
def health() -> dict[str, str]:
    """现场版本核对：runtime_fingerprint 是进程启动时刻的运行时指纹。

    与宿主机 `python -c 'from app.config.provenance import fingerprint; print(fingerprint())'`
    比对：一致说明在用进程加载的是当前工作树；不一致说明进程是旧版本、需重载。
    不含凭据或环境值。
    """
    return {"status": "ok", "backend": backend_label(), **_BOOT}


# ---------- POST ----------

@app.post("/api/chat")
async def chat(dto: ChatDTO, x_user_id: str = Header(default="")) -> dict[str, Any]:
    """在线问答主链：harness 手写控制流（triage→plan→execute→verify→answer）。

    构型来自 my-harness：工具注册表（registry 永不抛）+ 计划三道关 +
    显式路由 + 一轮换面 replan；治理闸（项目隔离/废止/待确认/适用范围/
    主题对齐/类别约束）与旧管线共用同一份 evaluate_evidence，不分叉。
    旧样例通道（无身份/无 MySQL）由 harness 内部委托旧 pipeline。
    """
    if not dto.question.strip():
        raise HTTPException(status_code=400, detail="question 不能为空")
    user_id = _identity(x_user_id)
    if not user_id:
        raise HTTPException(status_code=401, detail="未识别的操作身份（X-User-Id 头必填）")
    # 多选空间：server 只解析范围，权限统一由 ask() 的 resolve_scope 逐个核对，
    # 任一无权限即 403，不静默丢弃——否则用户勾了甲乙却只查了甲。
    raw_ids = list(dto.space_ids) or ([dto.space_id.strip()] if dto.space_id.strip() else [])
    space_ids = [s.strip() for s in raw_ids if str(s).strip()]
    from app.config.settings import settings
    if not settings.mysql.configured:
        raise HTTPException(status_code=503, detail="业务知识库未配置")
    if not space_ids:
        raise HTTPException(400, '请先选择查询空间')
    from app.service.telemetry import set_root
    set_root(session_id=dto.session_id.strip(),
             conversation_key=f"qa:{user_id}:{'+'.join(sorted(space_ids))}:{dto.session_id.strip()}"
                              if dto.session_id.strip() else "",
             route="api/chat", model=settings.llm.model if settings.llm.configured else "rule")
    try:
        day = WikiDate.fromisoformat(dto.as_of_date.strip()) if dto.as_of_date.strip() else WikiDate.today()
        if day != WikiDate.today():
            raise HTTPException(400,'精简版只查询当前激活知识，不再支持历史或未来生效日期')
    except ValueError:
        raise HTTPException(status_code=400, detail="业务日期格式应为 YYYY-MM-DD") from None
    try:
        # 在线问答必须指定空间；权限已在上方按成员表逐空间核对。
        from app.agent.harness.control import ask as harness_ask
        return await harness_ask(dto.question.strip(), user_id=user_id,
                                 as_of_date=day.isoformat() if dto.as_of_date.strip() else "", run_id=f"http-{uuid4().hex}",
                                 session_id=dto.session_id.strip(),
                                 space_id=space_ids[0], space_ids=space_ids,
                                 resume=dto.resume)
    except ApiError as exc:
        raise HTTPException(exc.status, exc.message) from None
    except MysqlUnavailable:
        raise HTTPException(status_code=503, detail="业务知识库暂不可用，请稍后重试") from None


@app.post("/api/upload")
def upload(dto: UploadDTO, x_user_id: str = Header(default="")) -> dict[str, Any]:
    try:
        return upload_material(
            operator_id=_identity(x_user_id),
            project_id=dto.project.strip(),
            space_id=dto.space_id.strip(),
            topic=dto.topic.strip(),
            source_type=dto.source_type.strip(),
            content=dto.content,
            source_name=dto.source_name.strip(),
            source_id=dto.source_id.strip(),
            generated_at=dto.generated_at,
            knowledge_type=dto.knowledge_type.strip(),
        )
    except ApiError as exc:
        return _api_error(exc)


@app.post("/api/projects/{project_id}/members")
def add_project_member(project_id: str, dto: MemberDTO, x_user_id: str = Header(default="")) -> JSONResponse:
    try:
        status, body = add_member(
            operator_id=_identity(x_user_id),
            project_id=project_id,
            target_user_id=dto.user_id.strip(),
            role=dto.role.strip(),
        )
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=status, content=body)


@app.get("/api/projects/{project_id}/members")
def get_project_members(project_id: str, x_user_id: str = Header(default="")) -> JSONResponse:
    """列出项目成员：仅项目成员可见，非成员 403 不泄露名单。"""
    try:
        rows = list_members(project_id=project_id, viewer_id=_identity(x_user_id))
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=200, content={"project_id": project_id, "members": rows})


@app.delete("/api/projects/{project_id}/members")
def delete_project_member(project_id: str, dto: MemberDTO, x_user_id: str = Header(default="")) -> JSONResponse:
    """移除项目成员：仅项目 owner 可操作；409 保护最后一位负责人。"""
    try:
        status, body = remove_member(
            operator_id=_identity(x_user_id),
            project_id=project_id,
            target_user_id=dto.user_id.strip(),
        )
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=status, content=body)


@app.get("/api/projects/{project_id}/reviews")
def get_review_board(project_id: str, x_user_id: str = Header(default="")) -> JSONResponse:
    """确认工作台数据：候选版本（待确认）+ 已确认版本（供选替代旧版）。"""
    try:
        data = list_review_items(project_id=project_id, viewer_id=_identity(x_user_id))
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=200, content={"project_id": project_id, **data})


@app.post("/api/knowledge/confirm")
def confirm_candidate(dto: ConfirmDTO, x_user_id: str = Header(default="")) -> JSONResponse:
    """负责人立即激活知识；可在同一事务停用指定旧知识。"""
    try:
        kid=dto.knowledge_id.strip() or dto.version_id.strip()
        if not kid:raise ApiError(400,'请提供知识 ID')
        body = confirm_version(version_id=kid,confirmer_id=_identity(x_user_id),supersedes_version_id=dto.replace_id.strip())
    except ApiError as exc:
        return _api_error(exc)
    except NotFoundError as exc:
        return JSONResponse(status_code=404, content={"error": str(exc)})
    except ConfirmError as exc:
        return JSONResponse(status_code=409, content={"error": str(exc)})
    except Exception as exc:  # MysqlUnavailable 等基础设施问题
        logger.exception("confirm 请求失败")
        return JSONResponse(status_code=503, content={"error": f"{type(exc).__name__}: {exc}"})
    return JSONResponse(status_code=200, content=body)


@app.get("/api/spaces")
def get_spaces(x_user_id: str = Header(default="")) -> JSONResponse:
    """当前身份可读的空间列表 + 角色（前端上传/确认面板下拉用）。"""
    try:
        spaces = list_spaces_for_user(_identity(x_user_id))
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=200, content={"spaces": spaces})


@app.get("/api/spaces/{space_id}/reviews")
def get_space_review_board(space_id: str, x_user_id: str = Header(default="")) -> JSONResponse:
    """确认工作台（按空间）：公共空间用本路由，项目空间沿用旧路由。"""
    try:
        data = list_review_items(space_id=space_id, viewer_id=_identity(x_user_id))
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=200, content={"space_id": space_id, **data})


@app.get("/wiki", response_class=HTMLResponse)
def wiki_home():
    return HTMLResponse((ROOT / "web" / "wiki.html").read_text(encoding="utf-8"))


@app.get('/wiki-explorer.js')
def wiki_explorer_script():
    from fastapi.responses import Response
    return Response((ROOT / 'web' / 'wiki-explorer.js').read_text(encoding='utf-8'),
                    media_type='application/javascript', headers={'Cache-Control': 'no-store'})


from datetime import date as WikiDate


@app.get("/api/wiki/{space_id}")
def wiki_page(space_id: str, as_of_date: WikiDate | None = None, topic: str = "",
              history: int = 0, x_user_id: str = Header(default=""), source_type: str = ""):
    """知识手册（只读）。history=1 展开已结束的历史版本，同一空间授权与撤回约束。"""
    from app.service.wiki import read_wiki
    try:
        return JSONResponse(
            read_wiki(_identity(x_user_id), space_id, as_of_date, topic, bool(history), source_type),
            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)


@app.get("/api/wiki/{space_id}/graph")
def wiki_graph(space_id: str, as_of_date: WikiDate | None = None, topic: str = "",
               category: str = "", history: int = 0, x_user_id: str = Header(default="")):
    """知识关系图（只读）：主题→收录→版本、版本→替代→旧版、版本→依据→来源修订。

    权限与手册同源；history=1 时展开已结束的历史版本（同一权限约束）。
    """
    from app.service.wiki import read_wiki_graph
    try:
        data = read_wiki_graph(_identity(x_user_id), space_id, as_of_date,
                               topic.strip(), category.strip(), bool(history))
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/api/wiki/{space_id}/compile")
async def compile_wiki(space_id: str, x_user_id: str = Header(default="")):
    from app.service.compiled_wiki import draft
    try:
        return await draft(_identity(x_user_id), space_id)
    except ApiError as exc:
        return _api_error(exc)
    except Exception:
        raise HTTPException(503, 'Wiki编译失败，保留原始主题与现有已发布内容') from None


@app.post("/api/wiki/{space_id}/publish")
def publish_wiki(space_id: str, body: dict, x_user_id: str = Header(default="")):
    from app.service.compiled_wiki import publish
    try:
        return publish(_identity(x_user_id), space_id, body.get('draft_id', ''), body.get('reason',''))
    except ApiError as exc:
        return _api_error(exc)


@app.post("/api/wiki/{space_id}/rollback")
def rollback_wiki(space_id: str, body: dict, x_user_id: str = Header(default="")):
    from app.service.compiled_wiki import rollback
    try:
        return rollback(_identity(x_user_id), space_id, body.get('release_id'))
    except ApiError as exc:
        return _api_error(exc)


@app.get("/api/wiki/{space_id}/pages")
def wiki_topics(space_id: str, as_of_date: WikiDate | None = None, history: int = 0,
                x_user_id: str = Header(default=""), source_type: str = ''):
    from app.service.wiki_knowledge import build_pages
    try:
        return JSONResponse(build_pages(_identity(x_user_id), space_id, as_of_date, bool(history), source_type, reader=True),
                            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)


@app.get("/api/wiki/{space_id}/evidence/{block_id}")
def wiki_evidence(space_id: str, block_id: str, release_id: str, x_user_id: str = Header(default="")):
    from app.service.wiki_explore import document_evidence
    try:
        return JSONResponse(document_evidence(_identity(x_user_id), space_id, block_id, release_id),
                            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)


@app.get("/api/wiki/{space_id}/network")
def wiki_network(space_id: str, as_of_date: WikiDate | None = None, history: int = 0,
                 x_user_id: str = Header(default=""), source_type: str = ''):
    from app.service.wiki_knowledge import build_pages, knowledge_graph
    try:
        return JSONResponse(knowledge_graph(build_pages(_identity(x_user_id), space_id, as_of_date, bool(history), source_type)),
                            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)


@app.post("/api/wiki/{space_id}/pages/{page_id}/synthesize")
async def wiki_synthesis(space_id: str, page_id: str, as_of_date: WikiDate | None = None,
                         x_user_id: str = Header(default=""), source_type: str = ''):
    from app.service.wiki_knowledge import synthesize_page
    try:
        return JSONResponse(await synthesize_page(_identity(x_user_id), space_id, page_id, as_of_date, source_type),
                            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)
    except MysqlUnavailable:
        raise HTTPException(status_code=503, detail="业务知识库暂不可用") from None
    except Exception:
        raise HTTPException(status_code=503, detail="模型整理暂不可用，可继续查阅原始主题页") from None


@app.get("/api/wiki/{space_id}/library")
def wiki_library(space_id: str, as_of_date: WikiDate | None = None, x_user_id: str = Header(default="")):
    """当前空间的 Wiki 库：发布版本 + 主题页总览，服务端先校验身份可读该空间。"""
    from app.service.wiki_explore import library
    try:
        return JSONResponse(library(_identity(x_user_id), space_id, as_of_date),
                            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)


@app.get("/api/wiki/{space_id}/source-map")
def wiki_source_map(space_id: str, x_user_id: str = Header(default="")):
    """当前空间的原文↔分块：服务端校验身份，撤回与删除屏障生效。"""
    from app.service.wiki_explore import source_block_map
    try:
        return JSONResponse(source_block_map(_identity(x_user_id), space_id),
                            headers={"Cache-Control": "no-store"})
    except ApiError as exc:
        return _api_error(exc)


@app.get("/api/wiki/{space_id}/impact")
def wiki_impact(space_id: str, source_type: str = "", source_id: str = "", source_name: str = "",
                revision_id: str = "", x_user_id: str = Header(default="")):
    """受影响主题反向查询（只读）：一个来源支撑了哪些主题/版本。

    撤回前评估用：空间可读人可查；结果带撤回标记但不隐藏版本清单。
    定位：revision_id 直查（关系图节点上就有），或 source_type + source_id/source_name。
    """
    from app.service.source_lifecycle import impacted_topics
    try:
        data = impacted_topics(
            viewer_id=_identity(x_user_id),
            space_id=space_id,
            source_type=source_type.strip(),
            source_id=source_id.strip(),
            source_name=source_name.strip(),
            revision_id=revision_id.strip(),
        )
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/api/knowledge/withdraw")
def withdraw_knowledge_source(dto: WithdrawDTO, x_user_id: str = Header(default="")) -> JSONResponse:
    """受控撤回来源（任务单 4.3）：发布资格专属；同来源全部修订一起撤。

    撤回后 load_retrievable_items 在 SQL 层排除该来源，问答/手册/关系图即时消失。
    两种定位：revision_id 直查（确认工作台版本行上就有），或 source_type+id/name。
    """
    from app.service.source_lifecycle import withdraw_by_revision, withdraw_source
    try:
        if dto.revision_id.strip():
            body = withdraw_by_revision(
                operator_id=_identity(x_user_id),
                space_id=dto.space_id.strip(),
                revision_id=dto.revision_id.strip(),
            )
        else:
            body = withdraw_source(
                operator_id=_identity(x_user_id),
                space_id=dto.space_id.strip(),
                source_type=dto.source_type.strip(),
                source_id=dto.source_id.strip(),
                source_name=dto.source_name.strip(),
            )
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=200, content=body)


@app.get("/api/spaces/{space_id}/history")
def get_space_history(space_id: str, x_user_id: str = Header(default="")) -> JSONResponse:
    """已取消的版本历史入口，返回 410。"""
    try:
        from app.service.knowledge_db import list_space_history
        data = list_space_history(space_id=space_id, viewer_id=_identity(x_user_id))
    except ApiError as exc:
        return _api_error(exc)
    return JSONResponse(status_code=200, content=data)


@app.get('/api/meta')
def metadata():
    import json
    from pathlib import Path
    from app.service.space_service import KNOWLEDGE_TYPES
    from app.service.ingest_service import SOURCE_TYPES
    from app.store.mysql_client import query

    # /api/meta 是前端身份数据的唯一权威源：
    # - user_id 列表来自 project_members 表（加成员后前端自动出现）；
    # - 中文显示名来自 bootstrap.json 的 demo_identities.labels；
    # - role_hint / spaces 由成员表实时算出，前端只渲染、不再逐个请求 /api/spaces 拼文案。
    # 对照身份（u_ghost 等）不进下拉：它是测试反例，自动化测试用 X-User-Id 直连即可。
    from app.service.space_service import list_spaces_for_user, project_spaces

    demo = []
    try:
        bootstrap_path = Path(__file__).resolve().parents[2] / 'config' / 'bootstrap.json'
        cfg = json.loads(bootstrap_path.read_text(encoding='utf-8')).get('demo_identities', {})
        labels = cfg.get('labels', {})
        # 空间名短写映射：space_team_public→公共，丙项目空间→丙，供 role_hint 用。
        space_short = {s['space_id']: ('公共' if s['space_type'] == 'team_public'
                                       else (s.get('name') or '').replace('项目空间', ''))
                       for s in project_spaces()}
        for row in query('SELECT DISTINCT user_id FROM project_members ORDER BY user_id'):
            uid = row['user_id']
            mine = list_spaces_for_user(uid)
            owners = [space_short.get(s['space_id'], s['name']) for s in mine if s['my_role'] == '项目owner']
            members = [space_short.get(s['space_id'], s['name']) for s in mine if s['my_role'] == '项目member']
            bits = []
            if owners:
                bits.append('＋'.join(owners) + '负责人')
            if members:
                bits.append('＋'.join(members) + '成员')
            demo.append(dict(
                user_id=uid,
                label=labels.get(uid, uid),
                role_hint='＋'.join(bits),
                spaces=[dict(space_id=s['space_id'], name=s['name'], role=s['my_role']) for s in mine],
            ))
    except Exception as exc:
        logger.warning('demo_identities 读取失败，返回空列表：%s', exc)

    return dict(knowledge_types=KNOWLEDGE_TYPES,source_types={k:v[0] for k,v in SOURCE_TYPES.items()},
                demo_users=demo,time_zone='Asia/Shanghai',mode='current_active')


@app.get('/api/projects/{project_id}/knowledge')
def project_knowledge(project_id:str,x_user_id:str=Header(default='')):
    try:return list_review_items(project_id=project_id,viewer_id=_identity(x_user_id))
    except ApiError as exc:return _api_error(exc)


@app.patch('/api/knowledge/{knowledge_id}/activation')
def activation(knowledge_id:str,dto:ActivationDTO,x_user_id:str=Header(default='')):
    from app.service.knowledge_db import set_activation
    try:return set_activation(knowledge_id=knowledge_id,operator_id=_identity(x_user_id),active=dto.active,replace_id=dto.replace_id,reason=dto.reason)
    except ApiError as exc:return _api_error(exc)
    except NotFoundError as exc:raise HTTPException(404,str(exc)) from None
    except ConfirmError as exc:raise HTTPException(409,str(exc)) from None


@app.post('/api/knowledge/{knowledge_id}/activation-preview')
async def activation_preview(knowledge_id:str,dto:ActivationDTO,x_user_id:str=Header(default='')):
    from app.service.wiki_activation import preview
    try:return await preview(knowledge_id,_identity(x_user_id),dto.active,dto.replace_id)
    except ApiError as exc:return _api_error(exc)
    except NotFoundError as exc:raise HTTPException(404,str(exc)) from None
    except ConfirmError as exc:raise HTTPException(409,str(exc)) from None


@app.post('/api/knowledge/{knowledge_id}/decision')
def review_decision(knowledge_id:str,dto:ReviewDecisionDTO,x_user_id:str=Header(default='')):
    """负责人审核候选：approve 激活（含锚点校验），驳回则物理删除。成员一律 403。"""
    from app.service import review_service
    try:
        if dto.approve:
            return review_service.approve(knowledge_id,_identity(x_user_id),dto.replace_id)
        return review_service.reject(knowledge_id,_identity(x_user_id))
    except ApiError as exc:return _api_error(exc)
    except NotFoundError as exc:raise HTTPException(404,str(exc)) from None
    except ConfirmError as exc:raise HTTPException(409,str(exc)) from None


@app.put('/api/knowledge/{knowledge_id}')
def edit_content(knowledge_id:str,dto:KnowledgeEditDTO,x_user_id:str=Header(default='')):
    from app.service.knowledge_db import edit_knowledge
    try:return edit_knowledge(knowledge_id=knowledge_id,operator_id=_identity(x_user_id),title=dto.title,content=dto.content,knowledge_type=dto.type)
    except ApiError as exc:return _api_error(exc)
    except NotFoundError as exc:raise HTTPException(404,str(exc)) from None


@app.get('/api/projects/{project_id}/documents')
def documents(project_id:str,x_user_id:str=Header(default='')):
    from app.service.source_lifecycle import list_documents
    try:return dict(items=list_documents(project_id=project_id,viewer_id=_identity(x_user_id)))
    except ApiError as exc:return _api_error(exc)


@app.get('/api/documents/{source_id}')
def document(source_id:str,x_user_id:str=Header(default='')):
    from app.service.source_lifecycle import read_document
    try:return read_document(source_id=source_id,viewer_id=_identity(x_user_id))
    except ApiError as exc:return _api_error(exc)


@app.patch('/api/documents/{source_id}')
def update_document_time(source_id:str,dto:DocumentTimeDTO,x_user_id:str=Header(default='')):
    from app.service.source_lifecycle import update_generated_time
    try:return update_generated_time(source_id=source_id,operator_id=_identity(x_user_id),generated_at=dto.generated_at)
    except ApiError as exc:return _api_error(exc)


@app.middleware('http')
async def reject_obsolete_date_options(request:Request,call_next):
    if request.url.path.startswith('/api/wiki/'):
        day=request.query_params.get('as_of_date','')
        if day and day != WikiDate.today().isoformat():
            return JSONResponse(status_code=400,content={'error':'精简版仅展示当前激活知识，不再提供历史日期回放'})
        if request.query_params.get('history','0') not in ('','0'):
            return JSONResponse(status_code=410,content={'error':'版本历史已取消，请查看当前知识与来源'})
    return await call_next(request)


def main() -> None:
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")


if __name__ == "__main__":
    main()

