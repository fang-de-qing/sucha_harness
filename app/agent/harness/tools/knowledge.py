"""只读知识工具集：治理主链第一批注册的能力（用户决议：只接只读检索）。

治理位置铁律：
- 权限（空间可读）与硬过滤（项目隔离/废止/待确认/适用范围）都在**工具内部**
  第一道执行，不在控制流里——工具返回的就是"该身份可看的检索结果"，
  越权内容根本不会进证据，filtered_out 留痕给评测表；
- 写操作（撤回/确认/上传）不注册：它们走显式 HTTP 接口与人工确认，
  绝不让问答链路顺手动库。
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel

from app.agent.harness.tools.spec import tool


# ---------------------------------------------------------------- knowledge_search


class KnowledgeSearchArgs(BaseModel):
    question: str
    user_id: str = ""            # 身份决定可读空间（权限第一道，工具内执行）
    project: str = ""            # triage 识别的 asked_project；空 = 未识别（unknown 通道）
    as_of_date: str = ""         # 业务日期，缺省今天
    backend: str = "keyword"     # 仅保留关键词补查
    top_k: int | None = None     # 缺省用全局配置
    cross_project: bool = False  # 比较技能用：同身份可读的多项目一并检索；权限已由 load_retrievable_items 裁过
    require_value: bool = False  # 比较技能用：只召回正文含可比数值的条目，避免"topic 命中但正文无数值"的假阳性


# 可比数值：与 compare._NUM 同口径（金额/百分比/次数/时长）；年份不算。
import re as _re
_COMPARABLE = _re.compile(r"\d+(?:\.\d+)?\s*(?:万元|亿元|元|%|个百分点|天|个月|次)")


def knowledge_search_handler(a: KnowledgeSearchArgs) -> dict:
    from app.capability.retriever import hard_filter, keyword_search

    as_of = a.as_of_date or date.today().isoformat()
    from app.service.knowledge_db import load_retrievable_items
    items = load_retrievable_items(a.user_id, as_of)

    # 治理主链硬过滤常开：这是闸门不是开关。基线对照（关闸实验）走旧 pipeline。
    # cross_project 只放宽"项目隔离"这一道，且 items 已按身份裁过——越权数据不在其中。
    kept, trace = hard_filter(items, a.project or "__none__",
                              allow_cross_project=a.cross_project)
    if a.backend not in ("", "keyword"):
        raise ValueError("正文补查只支持 keyword")
    backend = "keyword"
    used_backends = [backend]
    scope = kept
    if a.require_value:
        # 比较题先滤掉正文无数值的条目再检索：否则"预算决议"这类 topic 命中
        # 却无金额的条目会按生效日期排在"方案预算 280 万元"前面，占满 top_k。
        scope = [i for i in kept if _COMPARABLE.search(i.get("content", ""))]
        trace = list(trace) + [{"id": i["id"], "reason": "no_comparable_value"}
                               for i in kept if i not in scope]
    cands = keyword_search(scope, a.question, a.top_k)
    return {
        "backend": backend,
        "used_backends": used_backends,
        "candidates": cands,
        "filtered_out": trace,
        "count": len(cands),
        "as_of_date": as_of,
    }


knowledge_search = tool(
    name="knowledge_search",
    capability="retrieval_fallback",
    description="按身份可读范围检索已确认生效的知识；内置硬过滤闸（项目隔离/废止/待确认/适用范围），返回候选与过滤留痕。",
    args=KnowledgeSearchArgs,
)(knowledge_search_handler)


def wiki_search_handler(a: KnowledgeSearchArgs) -> dict:
    from app.service.wiki_knowledge import search_pages
    return search_pages(a.user_id, a.project, a.question, a.as_of_date or date.today().isoformat())


wiki_search = tool(
    name="wiki_search",
    capability="retrieval",
    description="导航授权主题页并读取整页当前依据，沿用证据裁决；关联只作导航。",
    args=KnowledgeSearchArgs,
)(wiki_search_handler)


# ---------------------------------------------------------------- project_list


class ProjectListArgs(BaseModel):
    user_id: str = ""


def project_list_handler(a: ProjectListArgs) -> dict:
    from app.service.space_service import list_spaces_for_user
    return {"spaces": list_spaces_for_user(a.user_id)}


project_list = tool(
    name="project_list",
    capability="project_list",
    description="列出当前身份可读的空间与角色（规划与审计用，只读）。",
    args=ProjectListArgs,
)(project_list_handler)


# ---------------------------------------------------------------- wiki_read


class WikiReadArgs(BaseModel):
    user_id: str
    space_id: str
    day: str = ""                # 业务日期 YYYY-MM-DD，缺省今天
    topic: str = ""              # 过滤单一主题
    include_history: bool = False


def wiki_read_handler(a: WikiReadArgs) -> dict:
    from app.service.wiki import read_wiki
    day = date.fromisoformat(a.day) if a.day else None
    return read_wiki(a.user_id, a.space_id, day, a.topic or None, a.include_history)


wiki_read = tool(
    name="wiki_read",
    capability="wiki_read",
    description="读取当前激活知识手册；项目权限与问答一致，不提供版本历史。",
    args=WikiReadArgs,
)(wiki_read_handler)


# ---------------------------------------------------------------- source_impact


class SourceImpactArgs(BaseModel):
    viewer_id: str
    space_id: str
    revision_id: str = ""        # 二选一：直接给修订标识
    source_type: str = ""        # 或 source_type + source_id/source_name 反查
    source_id: str = ""
    source_name: str = ""


def source_impact_handler(a: SourceImpactArgs) -> dict:
    from app.service.source_lifecycle import impacted_topics
    return impacted_topics(
        viewer_id=a.viewer_id,
        space_id=a.space_id,
        source_type=a.source_type,
        source_id=a.source_id,
        source_name=a.source_name,
        revision_id=a.revision_id,
    )


source_impact = tool(
    name="source_impact",
    capability="source_impact",
    description="反向查询一个来源支撑了哪些主题/知识（停用前核查，只读）。",
    args=SourceImpactArgs,
)(source_impact_handler)
