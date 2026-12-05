"""单对话内存会话：上下文压缩（不做跨会话持久化——用户决议"不搞多会话"）。

借鉴 conversational-RAG 的摘要缓冲模式（LangChain SummaryBufferMemory 同款思路）：
- 最近 FULL_KEEP 轮保留完整上下文（问题/项目/证据编号/业务日期）——指代消解靠它们；
- 更早的轮次逐条折进累积摘要（规则抽取，不调 LLM：省 token 且确定可测）；
- 全部内存态，服务重启即清空，TTL 兜底防泄漏——这是"单对话压缩"，
  不是会话管理系统，明确不做落库。

线程安全：chat 路由是 async 并发的，读写都过同一把锁。
"""

from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_SESSIONS: dict[str | tuple, dict] = {}


def _scope_ids(space_ids) -> tuple[str, ...]:
    """多选范围规范化：去空、去重、排序；换序等价。"""
    return tuple(sorted({s for s in (space_ids or []) if s}))


def scope_key(kind: str, user_id: str, space_ids, session_id: str):
    """问答/待办会话键按完整多选空间集合隔离。

    单空间保持历史键形 `(kind, user, space, session)`，旧取证与待办不用迁移；
    多空间用完整集合元组，避免"甲＋乙"与"甲＋丙"在同一会话里共用待办。
    """
    ids = _scope_ids(space_ids)
    if not session_id:
        return None
    # 无空间的历史问答会话仍用空串占位，保持旧样例的追问继承行为。
    return (kind, user_id, ids[0] if len(ids) == 1 else
            (ids if ids else ""), session_id)


def prompt_scope(prompt: dict | None) -> tuple[str, ...]:
    """读取待办里记录的范围；旧待办只有单个 space 字段。"""
    if not prompt:
        return ()
    spaces = prompt.get("spaces")
    if spaces is None:
        spaces = [prompt.get("space")] if prompt.get("space") else []
    return _scope_ids(spaces)


# --- G2 逐轮检查点 -------------------------------------------------------
# 检查点不是知识快照，只给"接着查什么"的线索：讨论对象、任务进度、待办。
# 金额/时效/权限/引用都在本轮从有效发布面重新核对，不在这里缓存。

def peek_prompt(key):
    """只读待办，不消费（G2 插话不吞待办：先判断意图再决定 exchange）。"""
    if not key or is_shadow_mode():
        return None
    with _LOCK:
        _sweep(time.time())
        return _SESSIONS.get(key, {}).get('prompt')


def is_shadow_mode() -> bool:
    from app.config.rollout import is_shadow
    return is_shadow()


def save_checkpoint(key, checkpoint: dict, *, expected_version=None) -> bool:
    """带版本的原子写检查点；版本落后于当前检查点时丢弃迟到响应。

    返回是否写入。调用方传 expected_version 时，只有它等于当前版本才写——
    防止慢响应把新焦点覆盖回旧焦点（在线多轮工单第③节）。
    """
    if not key:
        return False
    with _LOCK:
        now = time.time()
        _sweep(now)
        _reserve(key)
        s = _SESSIONS.setdefault(key, dict(turns=[], summary_parts=[]))
        current = s.get("checkpoint") or {}
        if expected_version is not None and int(current.get("version") or 0) != int(expected_version):
            return False
        s["checkpoint"] = dict(checkpoint)
        s["updated_at"] = now
        return True


def get_checkpoint(key) -> dict | None:
    if not key:
        return None
    with _LOCK:
        _sweep(time.time())
        return _SESSIONS.get(key, {}).get("checkpoint")


def apply_turn(key, *, turn_type: str, focus_refs: list[str] | None = None,
               step: str = "") -> dict | None:
    """换题/纠正时清掉旧焦点（不复用旧证据），但不动待办。

    待办只在用户主动取消或确认时消费（prompt_intent 决定），插话/换题不清。
    """
    cp = get_checkpoint(key) or {}
    cp["turn_type"] = turn_type
    if focus_refs is not None:
        cp["focus_refs"] = list(focus_refs)
    if step:
        cp["step"] = step
    if turn_type in ("correction", "topic_switch"):
        # 纠正与换题：旧证据焦点一律作废，避免复用已否认的依据。
        cp["focus_refs"] = []
        cp.pop("validated_evidence_ids", None)
    save_checkpoint(key, cp)
    return cp

TTL_SECONDS = 3600          # 一小时没动静的会话直接回收（内存态要自clean）
FULL_KEEP = 10               # 最近 10 轮保留完整上下文（指代消解窗口）


def _sweep(now: float) -> None:
    """惰性回收过期会话（调用方持锁）。"""
    dead = [sid for sid, s in _SESSIONS.items() if now - s["updated_at"] > TTL_SECONDS]
    for sid in dead:
        del _SESSIONS[sid]


MAX_SESSIONS=1024

def _reserve(key):
    if key not in _SESSIONS and len(_SESSIONS)>=MAX_SESSIONS:
        oldest=min(_SESSIONS,key=lambda k:_SESSIONS[k]['updated_at'])
        del _SESSIONS[oldest]

def _fold(t: dict) -> str:
    """单轮压成摘要片段：项目 + 问题前 20 字。"""
    proj = t.get("asked_project") or "?"
    q = (t.get("question") or "").strip()
    return f"{proj}:{q[:20]}"


def record(
    session_id: str,
    *,
    question: str,
    asked_project: str,
    evidence_ids: list[str],
    as_of_date: str,
    meeting_focus: str = "",
) -> None:
    """答完一轮记一笔。溢出 FULL_KEEP 的旧轮折进累积摘要（只增不覆盖）。"""
    if not session_id:
        return
    now = time.time()
    with _LOCK:
        _sweep(now)
        _reserve(session_id)
        s = _SESSIONS.setdefault(
            session_id,
            {"turns": [], "summary_parts": [], "updated_at": now},
        )
        s["turns"].append({
            "question": question[:1000],
            "asked_project": asked_project,
            "evidence_ids": list(evidence_ids or [])[:128],
            "as_of_date": as_of_date,
            "ts": now,
            "meeting_focus": meeting_focus,
        })
        overflow = s["turns"][:-FULL_KEEP] if len(s["turns"]) > FULL_KEEP else []
        for t in overflow:
            s["summary_parts"].append(_fold(t))
        s["summary_parts"] = s["summary_parts"][-(20-FULL_KEEP):]
        s["turns"] = s["turns"][-FULL_KEEP:]
        s["summary"] = "此前讨论过：" + "｜".join(s["summary_parts"]) if s["summary_parts"] else ""
        s["updated_at"] = now


def context(session_id: str) -> dict | None:
    """取会话上下文（给 triage 做指代消解与日期继承）。无会话返回 None。"""
    if not session_id:
        return None
    now = time.time()
    with _LOCK:
        _sweep(now)
        s = _SESSIONS.get(session_id)
        if not s or not s["turns"]:
            return None
        last = s["turns"][-1]
        return {
            "last_project": last.get("asked_project") or "",
            "meeting_focus": last.get("meeting_focus", ""),
            "last_as_of_date": last.get("as_of_date") or "",
            # 最近一问保留以支持指代；较早问题只保留主题，不传旧证据或旧答复。
            "recent_questions": [t["question"][:80] for t in s["turns"][:-1]]+[last["question"]],
            "summary": s.get("summary", ""),
        }


def drop(session_id: str) -> None:
    """显式清空（测试/调试用）。"""
    with _LOCK:
        _SESSIONS.pop(session_id, None)


def exchange_prompt(key, new=None):
    """一次性取走待澄清任务，或存入新任务；沿用内存锁与过期策略。"""
    if not key:
        return None
    from app.config.rollout import is_shadow
    if is_shadow():
        # 影子只读：既不消费正式待办，也不往正式会话里写澄清/确认任务。
        return None
    with _LOCK:
        now=time.time()
        _sweep(now)
        if new is None:
            return _SESSIONS.get(key,{}).pop('prompt',None)
        _reserve(key)
        session=_SESSIONS.setdefault(key,dict(turns=[],summary_parts=[]))
        session.update(prompt=new,updated_at=now)
