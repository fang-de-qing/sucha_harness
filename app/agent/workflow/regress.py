"""节点 6 · regress：知识更新后，用同批测试题重跑对比。

赛题明确要求"展示知识更新前后的回答变化与系统稳定性"。本节点不自己跑全量
（那是 service 的事），只负责在单次运行里打上回归标记，供评测脚本分组。
"""

from __future__ import annotations

from app.agent.workflow.state import WorkflowState


def regress_node(state: WorkflowState) -> dict:
    label = state.get("regression_label", "")
    if not label:
        return {}
    return {"regression_label": label}
