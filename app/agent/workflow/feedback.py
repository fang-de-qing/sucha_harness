"""节点 5 · feedback：记录字段级反馈，为"更新"提供依据。

赛题要求的闭环是"接入—问答—反馈—更新—回归"。本节点负责其中"反馈"：
记录哪条证据被指出过期/错误、用户最终采用什么。不修改知识库——
改库是显式动作（由评测脚本调 KnowledgeStore），避免模型误触发写操作。
"""

from __future__ import annotations

from app.agent.workflow.state import WorkflowState


def feedback_node(state: WorkflowState) -> dict:
    note = state.get("feedback_note", "")
    if not note:
        return {}
    # 本期只落到运行痕迹里；字段级结构化反馈在 v2 扩展。
    return {"feedback_note": note}
