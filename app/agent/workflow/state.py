"""图状态：一次问答在图里流动的样子。

用 TypedDict(total=False) 同 my-harness：节点只返回自己负责的键的增量，
没走过的键就不存在——「没检索」和「检索为空」是两件事，别用 None 占位。
约束靠纪律（节点只写自己的键），不靠类型系统。
"""

from __future__ import annotations

from typing import TypedDict

from app.model.contracts import Candidate, FilterTrace, KnowledgeItem


class WorkflowState(TypedDict, total=False):
    # 入口：由 service 填好
    run_id: str
    question: str
    user_id: str                # 服务端可信身份（X-User-Id）；为空 = 旧样例/评测模式
    as_of_date: str             # 业务日期 YYYY-MM-DD；空 = 今天
    asked_project: str          # triage 识别出的项目，"unknown" 表示没识别出来
    scenario: str               # triage 识别出的场景类型
    source: str                 # 检索数据源："mysql" / "legacy-json"，降级必须可见

    # retrieve 负责
    candidates: list[Candidate]
    filtered_out: list[FilterTrace]   # 被硬过滤掉的条目 + 原因（拿分证据）

    # verify 负责
    evidence: list[KnowledgeItem]
    sufficient: bool            # 证据是否够回答
    clarify_reason: str         # 不够/冲突时为什么

    # answer 负责
    reply: str
    backend: str                # "llm:<model>" / "rule" / "fallback"，降级必须可见

    # feedback / regress 负责（评测时才走）
    feedback_note: str
    regression_label: str
