"""宿主认证上下文：来源工具的身份与空间只认这里绑定的值，不认工具参数。

背景（A 项）：source_lookup / source_read 的入参里有 viewer_id / space_id，
那是「调用方声明」；若工具直接拿它做授权判断，任何能构造计划的路径都能
自报身份。真实入口（ask → run_harness）在会话开始时把已认证的身份和空间
绑进 ContextVar，工具从这里取值。参数保留只为 schema 兼容，不参与授权。

- 未绑定：拒绝来源回读（401），不退回参数值；
- 绑定后：参数与绑定不一致时以绑定为准，不放大权限。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

_BOUND: ContextVar[tuple[str, str] | None] = ContextVar("harness_bound_identity", default=None)


@contextmanager
def bind_identity(viewer_id: str, space_id: str):
    """会话边界绑定身份与空间；嵌套调用以最内层为准，退出自动恢复。"""
    token = _BOUND.set((str(viewer_id or ""), str(space_id or "")))
    try:
        yield
    finally:
        _BOUND.reset(token)


def current_identity() -> tuple[str, str] | None:
    return _BOUND.get()


def require_identity() -> tuple[str, str]:
    from app.service.member_service import ApiError

    bound = _BOUND.get()
    if not bound or not bound[0] or not bound[1]:
        raise ApiError(401, "来源回读需要宿主认证身份与空间")
    return bound
