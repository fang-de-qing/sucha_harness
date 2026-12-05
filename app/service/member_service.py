"""项目成员服务：任务单任务三。所有 4xx 语义在这里裁决，server 只做翻译。

身份模型（本期边界）：
- 操作人身份由"服务端可信上下文"提供，即 HTTP 头 X-User-Id（由本地网关注入），
  绝不从请求正文里的角色/用户名推断操作人是谁；
- 首位负责人由 scripts/migrate.py 的一次性初始化写入，
  不存在"首个请求自封负责人"的路径；
- user_id 是预置稳定 ID，不建用户表。

状态码契约（不泄露成员是否存在：403/409 的措辞不区分"目标在不在"）：
  201 新建成功          200 同关系同角色重复提交（幂等）
  409 同一对用户但角色不同（防借"添加"悄悄提权）
  400 角色非法          401 无身份          403 操作人不是本项目负责人
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from app.store.mysql_client import MysqlUnavailable, query


class ApiError(Exception):
    """带 HTTP 状态码的业务异常，server 层直接翻译。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


ROLES = ("member", "owner")
_FORBIDDEN_MSG = "无权执行该操作"  # 固定措辞：目标用户是否存在不体现在错误里


def get_role(project_id: str, user_id: str) -> str | None:
    """某人在某项目中的角色；无记录返回 None。"""
    rows = query(
        "SELECT role FROM project_members WHERE project_id=%s AND user_id=%s",
        (project_id, user_id),
    )
    return rows[0]["role"] if rows else None


def projects_of_user(user_id: str) -> dict[str, str]:
    """某人所属的全部项目 → {project_id: role}。"""
    rows = query("SELECT project_id, role FROM project_members WHERE user_id=%s", (user_id,))
    return {r["project_id"]: r["role"] for r in rows}


def list_members(*, project_id: str, viewer_id: str) -> list[dict[str, Any]]:
    """列出项目成员。仅项目成员可看，非成员 403（不泄露成员名单是否存在）。"""
    if not viewer_id:
        raise ApiError(401, "未识别的操作身份")
    if get_role(project_id, viewer_id) is None:
        raise ApiError(403, _FORBIDDEN_MSG)
    rows = query(
        "SELECT user_id, role, created_at, created_by FROM project_members "
        "WHERE project_id=%s ORDER BY role DESC, user_id",
        (project_id,),
    )
    for r in rows:
        r["created_at"] = str(r["created_at"])
    return rows


def add_member(*, operator_id: str, project_id: str, target_user_id: str, role: str) -> tuple[int, dict[str, Any]]:
    """添加项目成员。返回 (HTTP 状态码, 响应体)。"""
    if not operator_id:
        raise ApiError(401, "未识别的操作身份")
    if role not in ROLES:
        raise ApiError(400, f"角色只允许 member / owner，收到：{role}")
    if not project_id or not target_user_id:
        raise ApiError(400, "project_id 与 user_id 不能为空")

    try:
        op_role = get_role(project_id, operator_id)
    except MysqlUnavailable as exc:
        raise ApiError(503, f"成员库不可用：{exc}") from exc

    if op_role != "owner":  # None（连项目都无记录）与 member 同样 403，措辞一致
        raise ApiError(403, _FORBIDDEN_MSG)

    existing = get_role(project_id, target_user_id)
    if existing == role:
        return 200, {"project_id": project_id, "user_id": target_user_id, "role": role, "already_existed": True}
    if existing is not None:
        raise ApiError(409, "该用户在本项目已有不同角色，请走角色变更流程")

    from app.store.mysql_client import execute
    execute(
        "INSERT INTO project_members (project_id, user_id, role, created_by) VALUES (%s, %s, %s, %s)",
        (project_id, target_user_id, role, operator_id),
    )
    return 201, {
        "project_id": project_id,
        "user_id": target_user_id,
        "role": role,
        "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
    }


def remove_member(*, operator_id: str, project_id: str, target_user_id: str) -> tuple[int, dict[str, Any]]:
    """移除项目成员。仅 owner 可操作；不允许移除项目最后一个 owner（防项目失去管理入口）。"""
    if not operator_id:
        raise ApiError(401, "未识别的操作身份")
    if not project_id or not target_user_id:
        raise ApiError(400, "project_id 与 user_id 不能为空")

    try:
        op_role = get_role(project_id, operator_id)
    except MysqlUnavailable as exc:
        raise ApiError(503, f"成员库不可用：{exc}") from exc
    if op_role != "owner":
        raise ApiError(403, _FORBIDDEN_MSG)

    target_role = get_role(project_id, target_user_id)
    if target_role is None:
        # 与 add 的幂等哲学对齐：目标本就不在名单里，直接报 200 幂等返回
        return 200, {"project_id": project_id, "user_id": target_user_id, "removed": False, "already_absent": True}

    if target_role == "owner":
        owners = query(
            "SELECT COUNT(*) AS n FROM project_members WHERE project_id=%s AND role='owner'",
            (project_id,),
        )
        if owners and owners[0]["n"] <= 1:
            raise ApiError(409, "不能移除项目中最后一位负责人：请先添加新的负责人")

    from app.store.mysql_client import execute
    execute(
        "DELETE FROM project_members WHERE project_id=%s AND user_id=%s",
        (project_id, target_user_id),
    )
    return 200, {"project_id": project_id, "user_id": target_user_id, "removed": True}
