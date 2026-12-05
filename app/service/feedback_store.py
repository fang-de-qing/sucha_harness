"""反馈事件落盘：关联真实运行、来源修订与复测，不直接修改知识。"""
import json
import re
from datetime import datetime, timezone
from uuid import uuid4
from app.config.settings import settings
from app.service.member_service import ApiError
from app.service.knowledge_db import authorize
from app.service.trace_store import TRACE_DIR
from app.store.mysql_client import query

ROOT = settings.paths.runs_dir / "feedback"


def list_feedback(user, project):
    """负责人看本项目反馈，成员只看本人反馈。"""
    authorize(project, user)
    from app.service.member_service import get_role
    owner = get_role(project, user) == "owner"
    items = []
    for path in ROOT.glob("*.json"):
        event = json.loads(path.read_text(encoding="utf-8"))
        if event.get("project") == project and (owner or event.get("user_id") == user):
            ids = event.get("knowledge_ids") or []
            if ids and event.get("status") not in ("resolved", "rejected"):
                active = query("SELECT id FROM knowledge_contents WHERE project_id=%s AND active=1 AND id IN %s",
                               (project, tuple(ids)))
                if active:
                    event["status"] = "awaiting_regression"
                    event["published_ids"] = [r["id"] for r in active]
            items.append(event)
    return {"items": sorted(items, key=lambda e: e.get("created_at", ""), reverse=True)}


def submit(user, run_id, note):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", run_id):
        raise ApiError(400, "运行编号格式不正确")
    path = TRACE_DIR / (run_id + ".json")
    if not path.exists():
        raise ApiError(404, "运行记录不可用")
    trace = json.loads(path.read_text(encoding="utf-8"))
    if trace.get("user_id") != user:
        raise ApiError(403, "只能反馈自己的问答")
    project = trace.get("asked_project", "")
    authorize(project, user)
    event = dict(id=uuid4().hex, project=project, user_id=user, run_id=run_id,
                 space_id=trace.get("space_id", ""), question=trace.get("question"), evidence_ids=trace.get("evidence_ids", []),
                 note=note, source_type="feedback", knowledge_type="feedback", status="pending_review",
                 created_at=datetime.now(timezone.utc).isoformat())
    # 反馈作为候选知识写入两张表：来源与信息类型都标"反馈"，待负责人审核激活。
    # 这是附加动作：写库失败不吞掉反馈事件本身，只记原因供前端显示。
    try:
        from app.service.upload_service import upload_material
        ingest = upload_material(
            operator_id=user, project_id=project,
            topic="反馈：" + (trace.get("question") or "")[:80],
            source_type="feedback", content=note,
            source_name="反馈（运行 " + run_id + "）",
            source_id="fb-" + event["id"], generated_at=datetime.now(),
            knowledge_type="feedback",
        )
        event["source_id"] = ingest["source_id"]
        event["knowledge_ids"] = ingest.get("created", [])
        event["review_status"] = "candidate"
    except Exception as exc:
        event["ingest_error"] = f"{type(exc).__name__}: {exc}"
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / (event["id"] + ".json")).write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
    return event


async def regress(user, feedback_id):
    """原提交人一键复问，不冒用他人身份；校验通过才关闭反馈。"""
    if not re.fullmatch(r"[a-f0-9]{32}", feedback_id):
        raise ApiError(404, "反馈不存在")
    path = ROOT / (feedback_id + ".json")
    if not path.exists():
        raise ApiError(404, "反馈不存在")
    event = json.loads(path.read_text(encoding="utf-8"))
    if event["user_id"] != user:
        raise ApiError(403, "请由原反馈提交人执行原题回归")
    authorize(event["project"], user)
    if event["status"] in ("rejected", "resolved"):
        raise ApiError(409, "反馈已结束")
    ids = event.get("knowledge_ids") or []
    active = query("SELECT id FROM knowledge_contents WHERE project_id=%s AND active=1 AND id IN %s",
                   (event["project"], tuple(ids))) if ids else []
    if not active:
        raise ApiError(409, "请先由负责人审核发布修订知识")
    from app.agent.harness.control import ask
    run_id = "regression-" + uuid4().hex
    scope = event.get("space_id", "")
    if not scope:
        from app.service.space_service import resolve_space
        scope = resolve_space(project_id=event["project"])[0]["space_id"]
    answer = await ask(event["question"], user_id=user, run_id=run_id, space_id=scope)
    expected = {r["id"] for r in active}
    passed = bool(expected & set(answer["evidence_ids"])) and not answer["clarify_reason"]
    event.update(status="resolved" if passed else "awaiting_regression",
                 regression_run_id=run_id, regression_passed=passed,
                 regression_reply=answer["reply"], regression_evidence_ids=answer["evidence_ids"],
                 regression_by=user)
    path.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
    return dict(feedback=event, answer=answer, passed=passed)


def resolve(user, feedback_id, knowledge_id, regression_run_id):
    if not re.fullmatch(r"[a-f0-9]{32}", feedback_id):
        raise ApiError(404, "反馈不存在")
    path = ROOT / (feedback_id + ".json")
    if not path.exists():
        raise ApiError(404, "反馈不存在")
    event = json.loads(path.read_text(encoding="utf-8"))
    authorize(event["project"], user, owner=True)
    rows = query("SELECT project_id,active FROM knowledge_contents WHERE id=%s", (knowledge_id,))
    if not rows or rows[0]["project_id"] != event["project"] or not rows[0]["active"]:
        raise ApiError(409, "修订知识必须属于本项目且已激活")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", regression_run_id):
        raise ApiError(400, "回归编号格式不正确")
    trace_path = TRACE_DIR / (regression_run_id + ".json")
    if not trace_path.exists():
        raise ApiError(409, "缺少回归记录")
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    if (trace.get("user_id") != event["user_id"] or trace.get("question") != event["question"]
            or knowledge_id not in trace.get("evidence_ids", []) or not trace.get("sufficient")):
        raise ApiError(409, "回归必须为同一成员的原问题，并引用已发布修订")
    event.update(status="resolved", resolved_by=user, knowledge_id=knowledge_id,
                 regression_run_id=regression_run_id)
    path.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
    return event
