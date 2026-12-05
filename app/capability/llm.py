"""模型网关：可选能力，不配就降级，绝不阻塞链路。

借鉴 my-harness 的两条硬规矩：
1. 没配 key 不是错误，是"根本没得选"——走规则，别假装调用失败；
2. backend 字段必须说明答案是谁产生的，否则兜底会被误判成"模型答得差"。

本期默认规则作答。接 LLM 时只需填 .env 的三个变量，链路不用改。
"""

from __future__ import annotations

import logging
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar

from app.config.settings import settings

# 角色只用于观测分栏，不改变函数签名（既有替身/测试无需跟着改）。
_role = ContextVar("llm_role", default="answer")


@contextmanager
def model_role(role: str):
    token = _role.set(role)
    try:
        yield
    finally:
        _role.reset(token)

logger = logging.getLogger(__name__)


async def complete(system: str, user: str) -> str:
    """模型网络调用不阻塞服务事件循环，编译期间旧发布版仍可查询。"""
    from time import perf_counter
    from app.service.telemetry import event
    started=perf_counter()
    fields=dict(model=settings.llm.model, role=_role.get())
    try:
        text,usage=await asyncio.to_thread(_complete_sync,system,user)
    except BaseException:
        event('llm',started,False,tool=_role.get(),**fields)
        raise
    event('llm',started,True,usage,tool=_role.get(),**fields)
    return text


def _complete_sync(system: str, user: str) -> tuple[str, dict | None]:
    """生成回答。没配模型时抛 RuntimeError，由调用方降级——不在这里假装成功。"""
    if not settings.llm.configured:
        raise RuntimeError("LLM not configured")

    # 用标准库 urllib 调 OpenAI 兼容端点，不引入 openai / httpx 依赖。
    import json
    import urllib.request

    payload = {
        "model": settings.llm.model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": settings.llm.temperature,
    }
    req = urllib.request.Request(
        settings.llm.base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {settings.llm.api_key}"},
    )

    # trust_env=False（国内端点如百炼）：绕开环境里的 HTTP_PROXY，避免多一跳。
    # 两种模式在 2026-11-27 实测都通，但按 my-harness 的既定约定走直连更稳。
    opener = (
        urllib.request.build_opener()
        if settings.llm.trust_env
        else urllib.request.build_opener(urllib.request.ProxyHandler({}))
    )
    with opener.open(req, timeout=settings.llm.timeout_seconds) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["choices"][0]["message"]["content"],body.get("usage")


def rule_answer(question: str, evidence_lines: list[str], evidence_ids: list[str]) -> str:
    """规则降级：只引用证据原文成文，不做任何推断。

    这是"没有模型也能跑"的底座，也是基线对照的一部分：它证明哪怕最朴素的实现，
    只要证据过滤对了，也不会串项目、不会用废止版本。
    """
    if not evidence_lines:
        return "未在知识库中找到当前生效且属于该项目的证据，无法给出可靠回答。请补充项目或明确具体规则。"

    parts = [f"根据知识库当前生效记录（证据：{', '.join(evidence_ids)}）："]
    parts.extend(f"- {line}" for line in evidence_lines)
    parts.append("以上仅引用知识库条目，未做推断。")
    return "\n".join(parts)
