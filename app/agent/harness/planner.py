"""planner：出计划。计划是数据，不是指令——进 executor 前先过三道关。

治理型 RAG 的规划刻意走**确定性规则通道**（v1 不开放 LLM 规划）：
工具面本来就小（只读检索类），让模型自由规划反而引入"绕过治理闸"的口子——
比如它可能规划出一个不带 user_id 的检索，或者一次跨项目大检索。
规则通道保证每一步都带身份、都带 asked_project，闸门不可能被规划绕开。
LLM 只在成文（answer）阶段介入。这是与 my-harness planner 的有意分歧。

三道关（与 my-harness 相同）：
1. 工具必须在注册表里（编造的工具名直接丢弃）；
2. 参数必须过该工具自己的 pydantic 校验（同一份 schema，两边读一个定义）；
3. 步数封顶（MAX_STEPS）——防止连环调用失控。
"""

from __future__ import annotations

import logging
from app.agent.harness.skills import source_impact

from pydantic import ValidationError

from app.agent.harness.intent import INTENT_SOURCE
from app.agent.harness.tools import registry as tool_registry

logger = logging.getLogger(__name__)

MAX_STEPS = 3
MAX_ROUNDS = 2        # 首轮 + 至多一次 replan；预算写死，不开放配置

# 动态参数约定：值以 @prev. 开头 = 执行时从上一个成功工具的结果里取值。
# 这是"计划是数据"的延伸——计划允许表达步间依赖，但取值规则是确定性的，
# 不给模型自由发挥的空间。路径写法：@prev.data.candidates.0.item.source
PREV_TOKEN = "@prev."


def _valid_steps(raw_steps: list) -> list[dict]:
    """三道关逐一过，过不了的丢弃并记日志，不让一颗老鼠屎进 executor。"""
    steps: list[dict] = []
    for item in raw_steps[:MAX_STEPS]:
        if not isinstance(item, dict):
            continue
        name = item.get("tool")
        spec = tool_registry.get(name) if isinstance(name, str) else None
        if spec is None:
            logger.warning("计划里出现未注册工具 %r，丢弃", name)
            continue
        arguments = item.get("arguments")
        arguments = arguments if isinstance(arguments, dict) else {}
        try:
            spec.args.model_validate(arguments)
        except ValidationError as exc:
            logger.warning("工具 %s 参数校验失败，丢弃：%s", name, exc.errors()[0])
            continue
        steps.append({"tool": name, "arguments": arguments})
    return steps


def _resolve_space_id(user_id: str, asked_project: str) -> str:
    """把 asked_project 解析成该身份可读的项目空间 ID；解析不了返回空（步骤跳过）。"""
    if not asked_project or asked_project == "unknown":
        return ""
    from app.service.space_service import list_spaces_for_user

    for s in list_spaces_for_user(user_id):
        if s.get("space_type") == "project" and s.get("project_id") == asked_project:
            return s["space_id"]
    return ""


def _tool_for(capability: str, fallback: str) -> str:
    """按能力解析工具名；注册表里没有该能力时回落默认名，由三道关再判。"""
    return tool_registry.resolve(capability) or fallback


def _search_step(question: str, asked_project: str, user_id: str, as_of_date: str,
                 capability: str = "retrieval_fallback") -> dict:
    """带身份的受治理检索——按能力选工具，不认具体名字。"""
    return {"tool": _tool_for(capability, "knowledge_search"), "arguments": {
        "question": question,
        "user_id": user_id,
        "project": asked_project,
        "as_of_date": as_of_date,
    }}


def rule_plan(question: str, asked_project: str, scenario: str,
              user_id: str, as_of_date: str, intent: str = "") -> list[dict]:
    """消费上游意图：核查走只读技能，明确项目先走 Wiki，未知项目先澄清。"""
    if intent == INTENT_SOURCE:
        space = _resolve_space_id(user_id, asked_project)
        return _valid_steps(source_impact.plan(question, user_id, space))
    if asked_project == "unknown":
        return _valid_steps([
            {"tool": _tool_for("project_list", "project_list"), "arguments": {"user_id": user_id}},
            _search_step(question, asked_project, user_id, as_of_date),
        ])

    # 明确项目走 Wiki 主检索面（按能力解析，注册第二个插件时换配置即可）。
    return _valid_steps([_search_step(question, asked_project, user_id, as_of_date,
                                      capability="retrieval")])


def replan_plan(question: str, asked_project: str, user_id: str,
                as_of_date: str, prev_backend: str = "") -> list[dict]:
    """Wiki 不足时只补查一次正文关键词；保留旧参数便于工具插件调用。"""
    return _valid_steps([_search_step(question, asked_project, user_id, as_of_date)])
