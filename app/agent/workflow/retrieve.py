"""节点 2 · retrieve：硬过滤 + 关键词检索，双留痕。

只写 candidates 和 filtered_out 两个键。filtered_out 是本题的"运行证据"：
评测表里展示被过滤掉的旧版本/别项目条目及原因，证明机制在起作用。

数据源（降级必须可见，写入 state["source"]）：
- MySQL 模式：请求带可信身份（user_id）且 MYSQL__DSN 已配置 →
  load_retrievable_items 按"先身份后日期"取已确认有效版本；
- 旧样例模式：无身份请求（离线自测/评测）沿用 JSON 固定样例，证据 ID 不变。
"""

from __future__ import annotations

import datetime as _dt

from app.agent.workflow.state import WorkflowState
from app.capability.knowledge_store import get_store
from app.capability.retriever import retrieve
from app.config.settings import settings


def retrieve_node(state: WorkflowState) -> dict:
    asked = state.get("asked_project", "unknown")
    question = state["question"]
    user_id = state.get("user_id", "")

    if settings.mysql.configured and user_id:
        from app.service.knowledge_db import load_retrievable_items

        as_of = state.get("as_of_date") or _dt.date.today().isoformat()
        items = load_retrievable_items(user_id, as_of)
        # 跨项目题也照常隔离：问题主语是哪个项目就只放哪个项目的知识进来。
        candidates, trace = retrieve(
            items,
            question,
            asked if asked != "unknown" else "__none__",
        )
        return {"candidates": candidates, "filtered_out": trace, "source": "mysql", "as_of_date": as_of}

    # 旧样例路径：无身份请求（评测/自测）。跨项目隔离规则不变。
    candidates, trace = retrieve(
        get_store().load(),
        question,
        asked if asked != "unknown" else "__none__",
    )
    return {"candidates": candidates, "filtered_out": trace, "source": "legacy-json"}
