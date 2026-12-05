"""一次运行在手写控制流里流动的样子。

沿用 my-harness 两条纪律：
- TypedDict + total=False：LangGraph 式按键合并不存在了（我们手写控制流），
  但「节点只写自己负责的键、没走过的键不存在」依然成立——
  「没有计划」和「计划为空」是两件事，别用 None 占位；
- 值必须 JSON 安全（datetime 在工具层就被 _json_safe 处理过）。
"""

from __future__ import annotations

from typing import TypedDict


class HarnessState(TypedDict, total=False):
    # 进控制流前填好
    run_id: str
    question: str
    space_id: str            # 当前前端选择、后端已校验的空间
    user_id: str
    as_of_date: str

    # triage + 意图层负责
    asked_project: str        # 规范项目 id 或 "unknown"
    space_ids: list[str]      # 本次勾选的空间（多选）；单空间时长度为 1
    scope_projects: list[str] # 勾选空间解析出的项目集合，供比较分组检索
    scenario: str             # normal / version_conflict / pending_change / cross_project / ...
    source: str               # "mysql"（治理主链）/"legacy-json"（旧样例通道）
    intent: str               # 问题类型：follow_up/source_query/history_query/rule_query/normal
    session_inherited: bool   # 本轮项目是否从会话上下文继承（指代消解）
    project_via_llm: bool     # 本轮项目是否由 LLM 路由兜底识别（规则层 unknown 时）

    # planner / executor 负责
    plan: list[dict]              # 当轮计划 [{"tool":..., "arguments":...}]，已过三道关
    skill: str                    # 实际运行的只读业务技能
    tool_results: list[dict]      # ToolResult.model_dump() 列表（跨轮累计，留痕）
    rounds: int                   # 实际执行轮数（1 或 2）
    replanned: bool               # 是否触发过 replan

    # verify 负责
    evidence: list[dict]          # 聚合后的证据条目
    filtered_out: list[dict]      # 硬过滤留痕（评测表用）
    sufficient: bool
    clarify_reason: str
    verdict: str              # 稳定枚举：pass / no_evidence / topic_mismatch / conflict / ...
    reason: str               # 与 clarify_reason 同源，控制流读它
    retryable: bool           # 裁决给的换面重查许可——控制流唯一读的 replan 依据
    missing_aspects: list[str] # 复合题中未被证据覆盖的事项（P1 缺项补查，只报缺什么不补造）

    # 证据补全（coverage_* 模式；baseline 不写这些键）
    completion_mode: str          # baseline / coverage_only / coverage_plus
    answer_items: list[dict]      # 待答项：id/aspect/required/status/support_ids/locations
    supplement_trigger: str       # no_gap / real_gap_with_cursor / ...
    supplement: dict              # 补证委派单与返回：delegated/steps/stop_reason/added_refs
    draft_coverage: dict          # 成文覆盖：patched/patches/missing/miss_stage

    # answer / 收尾负责
    reply: str
    backend: str

    # 收尾标记（沿用旧管线 feedback/regress 语义）
    feedback_note: str
    regression_label: str
