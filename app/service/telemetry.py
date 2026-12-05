"""请求级观测：只记耗时、调用次数、用量和父子 span，不记提示词或密钥。

一条请求一个 measure() 根；主控、工具、Reader、模型各自挂子 span。
跨轮关联用匿名 conversation_key 与调用方显式传来的 prev_trace_id，
不靠会话正文，也不把两轮合并成一次请求。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from time import perf_counter
from uuid import uuid4

_current = ContextVar("agent_meter", default=None)
_stack = ContextVar("agent_span_stack", default=())

_SECRET_KEY = __import__("re").compile(r"(?i)(api[_-]?key|token|password|dsn|secret|authorization)")


def _scrub(value, depth=0):
    """按 key 脱敏并截断长文本；trace 是索引，不是聊天记录仓库。"""
    if depth > 4:
        return "...(truncated)"
    if isinstance(value, dict):
        return {str(k): ("***" if _SECRET_KEY.search(str(k)) else _scrub(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, depth + 1) for v in value][:40]
    if isinstance(value, str) and len(value) > 240:
        return value[:240] + "...(truncated)"
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return type(value).__name__


@contextmanager
def measure(conversation_key: str = "", prev_trace_id: str = "",
            version: str = "", mode: str = "", route: str = "",
            session_id: str = ""):
    """建立请求根。已有 measure 时复用，避免嵌套把 trace_id 换掉。"""
    if _current.get() is not None:
        state = _current.get()
        set_root(conversation_key=conversation_key, prev_trace_id=prev_trace_id,
                 version=version, mode=mode, route=route, session_id=session_id)
        try:
            yield state
        finally:
            pass
        return
    started = perf_counter()
    root = dict(
        span_id="root", name="request", parent=None, status="ok",
        start_ms=0.0, duration_ms=0.0, started_at=datetime.now().astimezone().isoformat(timespec="milliseconds"),
        **_scrub(dict(conversation_key=conversation_key, prev_trace_id=prev_trace_id,
                      version=version, mode=mode, route=route, session_id=session_id)),
    )
    state = dict(trace_id=uuid4().hex, events=[], spans=[root], started=started,
                 root=root, finished_at="")
    t1 = _current.set(state)
    t2 = _stack.set(("root",))
    try:
        yield state
    except BaseException as exc:
        root["status"] = "error"
        root["error_code"] = type(exc).__name__
        raise
    finally:
        root["duration_ms"] = round((perf_counter() - started) * 1000, 2)
        state["finished_at"] = datetime.now().astimezone().isoformat(timespec="milliseconds")
        _stack.reset(t2)
        _current.reset(t1)


def set_root(**fields) -> None:
    state = _current.get()
    if state is None:
        return
    state["root"].update(_scrub(fields))


def current_trace_id() -> str:
    state = _current.get()
    return state["trace_id"] if state else ""


def mark(**fields) -> None:
    """给当前 span 补字段；没有 span 时落到根。"""
    state = _current.get()
    if state is None:
        return
    stack = _stack.get()
    span = next((s for s in state["spans"] if s["span_id"] == stack[-1]), state["root"]) if stack else state["root"]
    span.update(_scrub(fields))


@contextmanager
def span(name: str, **fields):
    """子 span；异常自动标 error，耗时用单调时钟。"""
    state = _current.get()
    if state is None:
        yield {}
        return
    stack = _stack.get() or ("root",)
    item = dict(span_id=uuid4().hex[:12], name=name, parent=stack[-1], status="ok",
                start_ms=round(max(0, perf_counter() - state["started"]) * 1000, 2),
                duration_ms=0.0, **_scrub(fields))
    state["spans"].append(item)
    token = _stack.set((*stack, item["span_id"]))
    try:
        yield item
    except BaseException as exc:
        item["status"] = "error"
        item["error_code"] = type(exc).__name__
        raise
    finally:
        item["duration_ms"] = round((perf_counter() - state["started"]) * 1000, 2) - item["start_ms"]
        item["duration_ms"] = round(max(0, item["duration_ms"]), 2)
        _stack.reset(token)


def event(kind, started, ok, usage=None, tool=None, **fields):
    """兼容既有 event() 调用；同时落一条可索引的 span。"""
    state = _current.get()
    if state is None:
        return
    item = dict(kind=kind, ms=round((perf_counter() - started) * 1000, 2), ok=bool(ok))
    item["start_ms"] = round(max(0, started - state["started"]) * 1000, 2)
    if tool is not None:
        item["tool"] = tool
    if kind == "llm" and isinstance(usage, dict):
        for k in ("prompt_tokens", "completion_tokens"):
            if isinstance(usage.get(k), int):
                item[k] = usage[k]
    state["events"].append(item)
    with span(kind, tool=tool, ok=bool(ok), **fields) as child:
        if not ok:
            child["status"] = "error"
        if kind == "llm":
            if isinstance(usage, dict) and all(isinstance(usage.get(k), int)
                                              for k in ("prompt_tokens", "completion_tokens")):
                child["provider_usage"] = {
                    "prompt_tokens": usage["prompt_tokens"],
                    "completion_tokens": usage["completion_tokens"],
                }
            else:
                child["provider_usage"] = "missing"


def trace_tree(state=None):
    state = state if state is not None else _current.get()
    if state is None:
        return {}
    by_parent: dict[str, list] = {}
    for s in state["spans"]:
        if s.get("parent") is None:      # 根不挂到自己下面
            continue
        by_parent.setdefault(s["parent"], []).append(s)

    def node(s):
        return {**s, "children": [node(c) for c in by_parent.get(s["span_id"], [])]}

    root = node(state["root"])
    return root


def summary(state=None):
    state = state if state is not None else _current.get()
    if state is None:
        return {}
    events = list(state["events"])
    calls = [e for e in events if e["kind"] == "llm"]
    missing = [s["name"] for s in state["spans"]
               if s.get("provider_usage") == "missing"]
    root = state["root"]
    return dict(
        trace_id=state["trace_id"],
        conversation_key=root.get("conversation_key", ""),
        prev_trace_id=root.get("prev_trace_id", ""),
        version=root.get("version", ""), mode=root.get("mode", ""),
        route=root.get("route", ""), session_id=root.get("session_id", ""),
        status=root.get("status", "ok"), error_code=root.get("error_code", ""),
        started_at=root.get("started_at", ""), finished_at=state.get("finished_at", ""),
        duration_ms=round((perf_counter() - state["started"]) * 1000, 2),
        llm_calls=len(calls), tool_calls=sum(e["kind"] == "tool" for e in events),
        errors=sum(not e["ok"] for e in events),
        usage_missing=sum(not all(k in e for k in ("prompt_tokens", "completion_tokens")) for e in calls),
        usage_covered=0 if not calls else sum(all(k in e for k in ("prompt_tokens", "completion_tokens")) for e in calls) / len(calls),
        missing_usage_spans=missing,
        prompt_tokens=sum(e.get("prompt_tokens", 0) for e in calls),
        completion_tokens=sum(e.get("completion_tokens", 0) for e in calls),
        events=events, spans=list(state["spans"]), trace=trace_tree(state),
    )
