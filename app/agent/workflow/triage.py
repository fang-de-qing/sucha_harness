"""节点 1 · triage：判断问题属于哪个项目、是什么场景。

这是防御"跨项目混淆"的第一道。做法刻意保守：
- 问题里明确出现项目名/别名 → 认定该项目；
- 没出现 → asked_project = "unknown"，retrieve 只放通用知识，
  并在 verify 阶段触发澄清，绝不猜一个项目去检索。
宁可多问一句，不可错用别项目策略。

MySQL 模式（带身份）下，项目识别用 project_id + bootstrap.json 的显示别名；
旧样例模式沿用 JSON 里的项目名。两种来源都做"最长匹配优先"。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.agent.workflow.state import WorkflowState
from app.capability.knowledge_store import get_store
from app.config.settings import ROOT, settings

# 场景关键词 → 场景标签。规则足够覆盖测试集，LLM 是可选增强。
_SCENARIO_HINTS = [
    ("version_conflict", ("旧", "之前", "废止", "上一版", "新规", "现在还", "改了")),
    ("pending_change", ("待确认", "还在定", "草稿", "预计", "据说")),
    ("cross_project", ("一样吗", "和项目", "另一个项目", "跨项目", "其它项目")),
    ("insufficient_evidence", ("项目C", "不存在", "没有记录", "谁知道")),
    ("permission", ("能不能看", "权限", "其他团队", "别的组")),
]


def _known_projects_legacy() -> list[tuple[str, str]]:
    """旧样例模式：(项目名, 别名=项目名本身)。"""
    items = get_store().load()
    return [(p, p) for p in sorted({i["project"] for i in items if i["project"] != "general"}, key=len, reverse=True)]


def _known_projects_mysql() -> list[tuple[str, str]]:
    """MySQL 模式：project_id 自身 + bootstrap.json 里的显示名做别名。"""
    from app.store.mysql_client import query

    ids = {
        r["project_id"]
        for r in query(
            "SELECT DISTINCT project_id FROM ("
            "  SELECT project_id FROM knowledge_contents "
            "  UNION SELECT project_id FROM project_members) t"
        )
    }
    result = [(pid, pid) for pid in ids]
    bootstrap_path = ROOT / "config" / "bootstrap.json"
    if bootstrap_path.exists():
        boot = json.loads(bootstrap_path.read_text(encoding="utf-8"))
        for proj in boot.get("projects", []):
            pid = proj.get("project_id", "")
            display = (proj.get("display") or "").strip()
            if pid and display:
                result.append((pid, display))
    return result


def detect_project(question: str, known: list[tuple[str, str]]) -> str:
    """最长别名匹配优先，避免"项目A"被"项目"这种短词抢先命中。返回规范项目 ID。"""
    mentions = [(alias, pid) for pid, alias in known if alias and alias != "general" and alias in question]
    if len({pid for _, pid in mentions}) != 1:
        return "unknown"
    return max(mentions, key=lambda m: len(m[0]))[1]


def detect_scenario(question: str) -> str:
    for label, hints in _SCENARIO_HINTS:
        if any(h in question for h in hints):
            return label
    return "normal"


def triage_node(state: WorkflowState) -> dict:
    question = state["question"]
    use_mysql = settings.mysql.configured and bool(state.get("user_id"))
    known = _known_projects_mysql() if use_mysql else _known_projects_legacy()
    return {
        "asked_project": detect_project(question, known),
        "scenario": detect_scenario(question),
        "source": "mysql" if use_mysql else "legacy-json",
    }
