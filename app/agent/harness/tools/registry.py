"""工具注册表 + 执行器：从「名字」到「一次调用记录」。

与 my-harness 同款契约——执行器只做四件事，顺序固定：
查表 → 校验参数 → 带超时执行 → 记成一条结果。
它**永不抛异常**：工具挂了是证据，不是接口故障。
上层拿到 ok=False 自己决定重试、换工具（replan）还是如实告诉用户「没查到」。

与 my-harness 的差异：超时默认值来自本包 spec 常量（byte-challenge 无预算段）。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from app.agent.harness.tools.spec import DEFAULT_TOOL_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

_TOOLS: dict[str, Any] = {}


class ToolResult(BaseModel):
    """一次调用的完整记录。它会被塞进 state，作为答复与评测表的依据。"""

    name: str
    capability: str = ""
    ok: bool
    data: Any = None
    error: str = ""
    error_type: str = ""          # 区分「工具自己报错」和「工具没跑起来」
    retryable: bool = False       # 参数错不可重试，网络超时可重试
    duration_ms: int = 0
    arguments: dict[str, Any] = {}


# ------------------------------------------------------------------ 注册


def register(*specs) -> None:
    """显式注册。重名直接炸——重名意味着两个人以为在定义同一个工具。"""
    for spec in specs:
        if spec.name in _TOOLS:
            raise ValueError(f"工具重名：{spec.name}")
        _TOOLS[spec.name] = spec


def unregister(name: str) -> None:
    """给测试用：注册了临时工具，用完得拆掉。"""
    _TOOLS.pop(name, None)


def get(name: str):
    return _TOOLS.get(name)


def specs() -> list:
    return list(_TOOLS.values())


def names() -> list[str]:
    return list(_TOOLS)


def resolve(capability: str) -> str:
    """按能力类型解析出当前注册的工具名——planner 用它而非硬编码名字。

    这是"换插件只改配置"的落点：注册第二个 capability='retrieval' 的工具后，
    调整注册清单顺序或覆写 PREFERRED_RETRIEVAL 即可切换，planner 一行不动。
    找不到该能力时返回空串，调用方按既有"步骤跳过"路径处理，不静默造工具。
    """
    preferred = PREFERRED.get(capability)
    if preferred and preferred in _TOOLS and _TOOLS[preferred].read_only and _TOOLS[preferred].capability == capability:
        return preferred
    for spec in _TOOLS.values():
        if spec.capability == capability and spec.read_only:
            return spec.name
    return ""


# 能力 → 首选工具名。只有需要覆盖注册顺序时才配置；留空 = 按注册顺序取第一个。
PREFERRED: dict[str, str] = {}


# ------------------------------------------------------------------ 执行


def _json_safe(value: Any) -> Any:
    """把 datetime / Decimal 等统一变成 JSON 能装的东西。

    必须在「进入 state 之前」做：state 会被评测脚本落盘，一个 datetime
    就够让整条链路 500。
    """
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _error(
    name: str,
    arguments: dict[str, Any],
    error_type: str,
    error: str,
    *,
    retryable: bool,
    started: float,
) -> ToolResult:
    return ToolResult(
        name=name,
        ok=False,
        error_type=error_type,
        error=error,
        retryable=retryable,
        duration_ms=int((time.perf_counter() - started) * 1000),
        arguments=arguments,
    )


async def invoke(name: str, arguments: dict[str, Any] | None = None) -> ToolResult:
    from app.service.telemetry import event, span
    started=time.perf_counter()
    tool_name=name if name in _TOOLS else '未注册'
    with span('tool.invoke', tool=tool_name,
              read_only=bool(_TOOLS[name].read_only) if name in _TOOLS else False) as child:
        try:
            result=await _invoke(name,arguments)
        except BaseException:
            child['status']='error'
            child['result_status']='tool_exception'
            event('tool',started,False,tool=tool_name)
            raise
        data=result.data if isinstance(result.data, dict) else {}
        child['result_status']='ok' if result.ok else (result.error_type or 'error')
        if result.ok:
            # 候选总数/展示数、可见来源与切片只写受控标识，不写正文。
            child['candidate_total']=data.get('count', data.get('total', ''))
            child['candidates_shown']=data.get('shown', len(data.get('candidates') or []))
            child['status_enum']=data.get('status', data.get('reason', ''))
            child['visible_sources']=sorted({
                c.get('source_id','') for c in (data.get('candidates') or [])
                if isinstance(c, dict)})
            child['visible_blocks']=sorted({
                p.get('block_id','') for p in (data.get('passages') or [])
                if isinstance(p, dict)})
            child['has_more']=bool(data.get('has_more', False))
        event('tool',started,result.ok,tool=tool_name)
        return result

async def _invoke(name,arguments):
    started = time.perf_counter()
    arguments = arguments or {}

    # ① 查表：没注册的名字不该走到网络，也不该抛 KeyError
    from app.config.rollout import source_read_enabled
    if name == "source_read" and not source_read_enabled():
        return _error(name, arguments, "SourceReadDisabled",
                      "新版来源读取已关闭，按回退预案走旧路径", retryable=False, started=started)
    spec = _TOOLS.get(name)
    if spec is None:
        return _error(
            name, arguments, "UnknownTool",
            f"未注册的工具：{name}（已注册：{', '.join(_TOOLS) or '无'}）",
            retryable=False, started=started,
        )

    if not spec.read_only:
        return _error(name, arguments, "ReadOnlyRequired", "问答工具必须只读", retryable=False, started=started)

    # ② 校验：参数错是「计划错了」，重试一万次也是同样参数 → 不可重试
    try:
        args = spec.args.model_validate(arguments)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "(根)"
        return _error(
            name, arguments, "InvalidArguments", f"{where}: {first['msg']}",
            retryable=False, started=started,
        )

    # ③ 执行：同步函数丢线程里跑，否则一个 CPU 密集工具卡住所有并发请求
    timeout = spec.timeout_seconds or DEFAULT_TOOL_TIMEOUT_SECONDS
    try:
        async with asyncio.timeout(timeout):
            if inspect.iscoroutinefunction(spec.handler):
                data = await spec.handler(args)
            else:
                data = await asyncio.to_thread(spec.handler, args)
            if spec.capability in ("retrieval", "retrieval_fallback"):
                if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
                    return _error(name, arguments, "InvalidOutput", "检索工具必须返回候选列表",
                                  retryable=False, started=started)
                data = await asyncio.to_thread(_recheck_candidates, name, data, arguments)
            data = _json_safe(data)
    except TimeoutError:
        return _error(
            name, arguments, "Timeout", f"超过 {timeout}s 未返回",
            retryable=spec.retryable, started=started,
        )
    except Exception as exc:
        logger.warning("工具 %s 失败：%s: %s", name, type(exc).__name__, exc)
        return _error(
            name, arguments, type(exc).__name__, str(exc) or "（无错误信息）",
            retryable=getattr(exc, "retryable", spec.retryable), started=started,
        )

    # ⑤ 记成结果：ok=True 也要有 duration，否则「慢」这件事查不出来
    return ToolResult(
        name=name,
        capability=spec.capability,
        ok=True,
        data=data,
        duration_ms=int((time.perf_counter() - started) * 1000),
        arguments=arguments,
    )


def _recheck_candidates(name: str, data: dict, arguments: dict) -> dict:
    """按 MySQL 当期激活集合复核插件返回的候选——不信任插件的过滤结果。"""
    user_id = str(arguments.get("user_id", "") or "")
    project = str(arguments.get("project", "") or "")
    # 比较技能显式请求跨项目：复核仍需按身份裁（load_retrievable_items 已做），
    # 但不能再按单一 project 把同身份可读的其他项目候选剔掉。
    cross = bool(arguments.get("cross_project", False))
    if not user_id:
        return {**data, "candidates": [], "count": 0, "filtered_out": [{"id": "*", "reason": "missing_identity"}]}
    try:
        from app.service.knowledge_db import load_retrievable_items
        from app.capability.retriever import hard_filter
        allowed_items, _ = hard_filter(load_retrievable_items(user_id), project,
                                       allow_cross_project=cross)
        allowed = {i["id"]: i for i in allowed_items}
    except Exception as exc:
        # 复核依赖不可用时，保守剔除全部候选（宁可澄清不可越权）；
        # 记录原因供评测表看到这次是宿主复核失败，不是插件没找到。
        logger.warning("宿主复核失败，剔除 %s 的全部候选：%s", name, exc)
        return {**data, "candidates": [], "count": 0,
                "filtered_out": list(data.get("filtered_out") or []) + [
                    {"id": "*", "reason": "host_recheck_unavailable"}]}
    candidates = data.get("candidates") or []
    kept, dropped = [], []
    for cand in candidates:
        item = cand.get("item") if isinstance(cand, dict) else None
        kid = item.get("id") if isinstance(item, dict) else cand.get("id") if isinstance(cand, dict) else None
        if isinstance(kid, str) and kid in allowed:
            kept.append({"item": allowed[kid], "score": cand.get("score", 0)})
        else:
            dropped.append({"id": kid, "reason": "host_recheck_denied"})
    if dropped:
        logger.warning("宿主复核剔除 %s 的 %d 条候选（已撤回/越权/非当期）", name, len(dropped))
    return {**data, "candidates": kept, "count": len(kept),
            "filtered_out": list(data.get("filtered_out") or []) + dropped}
