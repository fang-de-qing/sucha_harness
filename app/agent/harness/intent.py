"""意图识别 v2：别名注册 / 问题类型 / 追问指代消解 / LLM 项目兜底。

借鉴来源（学的是模式，不是代码）：
- LlamaIndex RouterQueryEngine 的选择器模式：候选项目带描述交给 LLM 做
  结构化选择（输出 JSON），选不出来就回落默认通道——我们只在**规则识别
  为 unknown 且 LLM 已配置**时才调它，且选错会被空间权限闸兜住（检索
  不到就澄清，不会泄露），所以这是安全的路由增强，不是裁决。
- RAGFlow 多轮意图分析：意图分类（new_query / follow_up / clarification /
  topic_switch）先行，follow_up 才需要上下文，指代消解是检索的前置条件。

分层设计（与旧 triage 的关系）：
- detect_project / detect_scenario 原样保留（治理闸还依赖 scenario）；
- 本模块新增的 intent（问题类型）与 project 解析增强是**正交层**：
  intent 决定计划面形态，project 解析决定检索范围，互不覆盖。
"""

from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger(__name__)

# 问题类型（决定计划面与是否需要会话上下文）
INTENT_FOLLOW_UP = "follow_up"        # 追问/指代："那乙呢""它呢""也一样吗"
INTENT_SOURCE = "source_query"        # 来源/撤回影响类
INTENT_HISTORY = "history_query"      # 问过去："之前是什么""旧版"
INTENT_RULE = "rule_query"            # 问现行规则
INTENT_NORMAL = "normal"

# 追问形态：短问句 + 呢 结尾（"那乙呢""它呢""那公共空间呢"），或"也一样/同样适用"
_FOLLOW_UP_TAIL = re.compile(r"^(?:那|那么)?(.+?)呢[？?!。！\s]*$")
_FOLLOW_UP_MISC = ("也一样", "同样是", "也适用", "还有呢", "也一样吗")

# 指代词：无实体追问，直接继承会话最近的项目
_PRONOUNS = ("它", "这个", "那个", "他", "她", "")

# 来源影响意图（planner 也用，收在这里避免两处词表漂移）
IMPACT_HINTS = ("影响哪些", "受影响", "撤回", "支撑了哪些", "哪些结论需要复核")

_HISTORY_HINTS = ("以前", "过去", "之前", "原来", "旧版", "上一版", "历史")
_RULE_HINTS = ("规则", "制度", "规定", "上限", "标准", "流程", "要求", "额度", "多少")


def _alias_variants(alias: str) -> list[str]:
    """后缀链剥离："甲项目空间"→"甲项目"→"甲"。短名只用于追问段精确匹配，
    不进 detect_project 的子串匹配（单字"甲"做子串会误伤别的句子）。"""
    variants = [alias]
    cur = alias
    while cur.endswith(("项目", "空间")) and len(cur) > 2:
        cur = cur[:-2]
        variants.append(cur)
    return variants


def build_alias_registry(known: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """扩充别名注册表：project_id + 显示名之外，补空间显示名与后缀链短名。

    - 空间显示名（"甲项目空间"）是用户真实会用的说法；
    - 后缀链（"甲项目空间"→"甲项目"→"甲"）覆盖追问里的省略叫法。
    """
    registry = list(known)
    try:
        # 空间显示名（"甲项目空间"）是用户真实会用的说法。只取结构化元数据
        # （空间名+project_id），不触碰任何知识内容——路由层不越权读知识。
        from app.service.space_service import project_spaces
        for r in project_spaces():
            name = (r.get("name") or "").strip()
            pid = r.get("project_id") or ""
            if name and pid and pid != "general":
                registry.append((name, pid))
    except Exception:
        pass  # 别名收集失败不阻塞：project_id + bootstrap 名仍在
    extra: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set(registry)
    for alias, pid in registry:
        for v in _alias_variants(alias):
            if v != alias and (v, pid) not in seen:
                seen.add((v, pid))
                extra.append((v, pid))
    return registry + extra


def expand_topic(question, registry, context, project):
    """仅对纯项目切换或纯指代补全上一问，不复制上一轮的答案或证据。"""
    match = _FOLLOW_UP_TAIL.fullmatch(question.strip())
    if not match or project == "unknown":
        return question
    seg = match.group(1).strip()
    if seg not in _PRONOUNS and (seg, project) not in registry:
        return question
    history = context.get("recent_questions") or []
    previous = history[-1] if history else ""
    old = context.get("last_project")
    aliases = sorted({a for a, p in registry if p == old and len(a) > 1}, key=len, reverse=True)
    names = [a for a, p in registry if p == project and a.endswith("项目")]
    for alias in aliases:
        if alias in previous:
            return previous.replace(alias, min(names, key=len) if names else project, 1)
    return question


def detect_intent(question: str) -> str:
    """问题类型。顺序有意义：追问形态最具体，先判。"""
    q = question.strip()
    if any(h in q for h in IMPACT_HINTS):
        return INTENT_SOURCE
    if _FOLLOW_UP_TAIL.match(q) or any(w in q for w in _FOLLOW_UP_MISC):
        return INTENT_FOLLOW_UP
    if any(h in q for h in _HISTORY_HINTS):
        return INTENT_HISTORY
    if any(h in q for h in _RULE_HINTS):
        return INTENT_RULE
    return INTENT_NORMAL


def resolve_follow_up(
    question: str, registry: list[tuple[str, str]], session_ctx: dict | None
) -> tuple[str, bool]:
    """追问指代消解：显式别名 > 会话继承；都失败返回 ("", False)。

    - "那乙项目呢" → 注册表精确匹配 → ("proj_yi", False)（显式，不算继承）
    - "那乙呢"     → 去后缀短名精确匹配 → ("proj_yi", False)
    - "它呢"       → 继承会话最近项目 → (last_project, True)
    - "那Q anything呢" → 识别不了，交回上层（LLM 兜底或澄清）
    """
    seg = ""
    m = _FOLLOW_UP_TAIL.match(question.strip())
    if m:
        seg = m.group(1).strip()
    if seg:
        exact = {(a, pid) for a, pid in registry if a == seg}
        if not exact:
            # 段内再去一遍后缀（"那乙项目空间呢"这类）
            stripped = seg[:-2] if seg.endswith("项目") else seg
            exact = {(a, pid) for a, pid in registry if a == stripped}
        if exact:
            return max(exact, key=lambda x: len(x[0]))[1], False
    if seg in _PRONOUNS and session_ctx:
        last = session_ctx.get("last_project") or ""
        if last and last != "unknown":
            return last, True
    return "", False


async def llm_project_fallback(question: str, registry: list[tuple[str, str]]) -> str:
    """LlamaIndex 选择器模式的落地：候选带描述交 LLM 结构化选择。

    只在规则层 unknown 且 LLM 已配置时调用。任何异常/越界输出 → unknown，
    绝不让路由层的幻觉变成检索范围——选错项目顶多查到空再澄清，
    空间权限闸保证不会因此泄露别的项目的知识。
    """
    from app.config.settings import settings

    if not settings.llm.configured:
        return "unknown"
    candidates = []
    seen: set[str] = set()
    for alias, pid in registry:
        if pid in seen or pid == "general":
            continue
        seen.add(pid)
        aliases = [a for a, p in registry if p == pid]
        candidates.append({"id": pid, "叫法": sorted(set(aliases), key=len, reverse=True)})
    try:
        from app.capability.llm import complete, model_role

        from app.agent.harness.skills.prompts import (
            PROJECT_ROUTE_PROMPT, ROUTE_CONFIDENCE_MIN, ProjectRoute, parse_llm_json,
        )

        with model_role("route"):
            raw = await complete(
                PROJECT_ROUTE_PROMPT,
                json.dumps({"候选项目": candidates, "问题": question}, ensure_ascii=False),
            )
        route = parse_llm_json(raw, ProjectRoute)
        pid = route.project_id.strip()
        # 置信度低于阈值不强行路由：猜错项目比多问一句糟糕。
        if route.confidence < ROUTE_CONFIDENCE_MIN:
            logger.info("LLM 项目兜底置信度不足（%.2f），回落 unknown", route.confidence)
            return "unknown"
        return pid if pid in seen else "unknown"
    except Exception as exc:
        logger.warning("LLM 项目兜底失败，回落 unknown：%s", exc)
        return "unknown"

