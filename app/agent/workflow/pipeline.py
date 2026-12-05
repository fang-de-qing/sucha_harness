"""工作流装配：六节点线性管道 + 唯一运行入口 + 顶层兜底。

借鉴 my-harness 的 graph.py：
- 节点函数各自只写自己的键，状态用 dict 合并；
- 显式分支：sufficient=False 时 answer 输出澄清（不是崩，也不是硬答）；
- 顶层再兜一层：任何节点抛异常都要有可用答复——"答不出来也要有答复"。

本版去掉 LangGraph 依赖，用简单的 async 顺序调用，零外部依赖可跑。
"""

from __future__ import annotations

import logging

from app.agent.workflow.answer import answer_node
from app.agent.workflow.feedback import feedback_node
from app.agent.workflow.regress import regress_node
from app.agent.workflow.retrieve import retrieve_node
from app.agent.workflow.state import WorkflowState
from app.agent.workflow.triage import triage_node
from app.agent.workflow.verify import verify_node
from app.capability.llm import rule_answer
from app.config.settings import backend_label, settings
from app.store.mysql_client import MysqlUnavailable

logger = logging.getLogger(__name__)


async def run_workflow(run_id: str, question: str, **extra: str) -> WorkflowState:
    """跑完整条链，返回最终状态。extra 可传 feedback_note / regression_label。"""
    state: WorkflowState = {"run_id": run_id, "question": question, **extra}  # type: ignore[typeddict-item]
    if extra.get("user_id") and not settings.mysql.configured:
        raise MysqlUnavailable("在线问答需要业务知识库")
    try:
        for node in (triage_node, retrieve_node, verify_node, answer_node, feedback_node, regress_node):
            if node is answer_node:
                state.update(await answer_node(state))
            else:
                state.update(node(state))  # type: ignore[arg-type]
        return state
    except MysqlUnavailable:
        raise
    except Exception as exc:
        logger.exception("workflow 异常 run=%s", run_id)
        state["reply"] = rule_answer(question, [], [])
        state["backend"] = f"fallback(workflow-error: {type(exc).__name__})"
        return state


async def ask(
    question: str,
    *,
    user_id: str = "",
    as_of_date: str = "",
    run_id: str = "local",
) -> dict:
    """CLI / service 共用的简接口：返回展示所需的最小集合。

    user_id 为空 = 旧样例/评测模式（JSON 固定样例库）；
    带 user_id 且 MySQL 已配置 = 正式读取链路（身份过滤 + 业务日期选版）。
    """
    state = await run_workflow(run_id, question, user_id=user_id, as_of_date=as_of_date)
    return {
        "question": question,
        "reply": state.get("reply", ""),
        "backend": state.get("backend", backend_label()),
        "asked_project": state.get("asked_project", "unknown"),
        "scenario": state.get("scenario", "normal"),
        "source": state.get("source", "legacy-json"),
        "retrieval_backend": settings.retrieval.backend,
        "as_of_date": state.get("as_of_date", ""),
        "evidence_ids": [i["id"] for i in state.get("evidence", [])],
        "filtered_out": state.get("filtered_out", []),
        "clarify_reason": state.get("clarify_reason", ""),
    }
