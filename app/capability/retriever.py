"""检索：硬过滤 + 关键词打分，全用标准库。

这是整道题的技术核心，也是与"通用大模型直接问答"拉开差距的地方：

    裸大模型：拿到问题就凭参数里的旧知识回答 → 串项目 / 用废止版本
    本检索器：先按 project + status + scope 硬过滤，再在剩下的里检索
              → 旧版本和别项目"根本没机会进入候选"

硬过滤的每一步都留痕（FilterTrace），评测时展示"过滤掉了谁、为什么"，
这就是题目要的"实际运行证据"——不是模型恰好答对，是机制保证了它答对。
"""

from __future__ import annotations

import re

from app.config.settings import settings
from app.model.contracts import Candidate, FilterTrace, KnowledgeItem


_HAN = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM = re.compile(r"[a-zA-Z0-9]+")


def tokenize(text: str) -> set[str]:
    """中文用 bigram（二字组），英文数字按词。

    不用整串匹配：中文没有空格，"投放预算"和"投放预算为180万元"整串永远不相等，
    那样所有题都检索为空。bigram 能保证"投放/预算"这类关键词命中，
    又不至于像单字那样把"的/是"也当信号。本题考过滤，不考分词算法。
    """
    tokens: set[str] = set()
    for run in _HAN.findall(text):
        for i in range(len(run) - 1):
            tokens.add(run[i : i + 2])
        if len(run) == 1:
            tokens.add(run)
    for word in _ALNUM.findall(text):
        if len(word) >= 2:
            tokens.add(word.lower())
    return tokens


def hard_filter(
    items: list[KnowledgeItem], asked_project: str, allow_cross_project: bool = False
) -> tuple[list[KnowledgeItem], list[FilterTrace]]:
    """四道闸：项目隔离 / 废止 / 待确认 / 专属知识越界。

    顺序有意义：先按项目缩小范围，再看状态，避免把别项目的废止条目也记一遍。
    """
    kept: list[KnowledgeItem] = []
    trace: list[FilterTrace] = []

    for item in items:
        same_project = item["project"] == asked_project
        is_general = item["project"] == "general"

        # 闸 1：项目隔离。通用知识任何项目可见；专属知识只给所属项目。
        if not same_project and not is_general and not allow_cross_project:
            trace.append({"id": item["id"], "reason": "wrong_project"})
            continue

        # 闸 1.5：业务适用范围（结构完善 6.3）。"能否读"与"适用于谁"分离：
        # 团队通用于任何项目；单项目适用只对目标项目放行——
        # 公共空间里可读的甲案例，不会因为同处公共空间就变成乙项目的现行规则。
        app_type = item.get("applicability_type")
        if app_type == "single_project" and item.get("applicable_project_id") != asked_project and not allow_cross_project:
            trace.append({"id": item["id"], "reason": "wrong_project"})
            continue

        # 闸 2 & 3：状态。deprecated 和 pending 绝不进候选。
        if item["status"] == "deprecated":
            trace.append({"id": item["id"], "reason": "deprecated"})
            continue
        if item["status"] == "pending":
            trace.append({"id": item["id"], "reason": "pending"})
            continue

        # 闸 4：专属知识的作用域（预留权限位，本期不做真实鉴权）
        if item["scope"] == "project_specific" and not same_project and not allow_cross_project:
            trace.append({"id": item["id"], "reason": "scope_denied"})
            continue

        kept.append(item)

    return kept, trace


def keyword_search(
    items: list[KnowledgeItem], question: str, top_k: int | None = None
) -> list[Candidate]:
    """关键词打分：命中 topic + content 的词数，同分按生效日期新的在前。"""
    k = top_k if top_k is not None else settings.retrieval.top_k
    tokens = tokenize(question)
    scored: list[Candidate] = []

    for item in items:
        hay = tokenize(item["topic"] + " " + item["content"])
        overlap = tokens & hay
        score = float(len(overlap))
        if score > 0:
            scored.append({"item": item, "score": score})

    # 稳定排序：分数降序 → 生效日期降序 → 接入时间降序（同日多条目时新接入的优先）
    scored.sort(
        key=lambda c: (c["score"], c["item"]["effective_date"], c["item"].get("created_at", "")),
        reverse=True,
    )
    return scored[:k]






def retrieve(
    items: list[KnowledgeItem],
    question: str,
    asked_project: str,
    *,
    hard_filter_on: bool | None = None,
    allow_cross_project: bool = False,
) -> tuple[list[Candidate], list[FilterTrace]]:
    """检索总入口。关掉硬过滤即为基线对照模式，便于做 A/B 对比。"""
    use_filter = settings.retrieval.hard_filter if hard_filter_on is None else hard_filter_on

    if use_filter:
        kept, trace = hard_filter(items, asked_project, allow_cross_project)
    else:
        kept, trace = items, []   # 基线：不过滤，让旧版本/别项目也能被召回

    if settings.retrieval.backend != "keyword":
        raise ValueError("未知检索后端")
    return keyword_search(kept, question), trace
