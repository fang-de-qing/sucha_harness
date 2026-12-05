"""在线多轮问答隔离夹具：甲乙两空间 + 现有口径冲突 + 同金额通用干扰。

只替换身份/空间/知识数据，不 mock chat 路由、不 mock 成文裁决。
用于 A/B/C 三轮语义断言；与现场 8765 数据无关。
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from tests.support.wiki_release import manifest

# 甲：当前 180 万；乙：方案 280 万（不同口径，不可排名）；通用：同金额 180 万干扰。
ROWS = [
    dict(id="V-JIA-180", topic="甲项目投放预算", content="甲项目当前投放预算为180万元，按季度复核。",
         source="甲预算方案v1", source_id="SRC-JIA", project="proj_jia", space_id="space_jia",
         status="active", active=1, knowledge_type="rule", scope="project_specific",
         tags=[], effective_date="", effective_to="", generated_at="2026-11-27 21:46:18",
         updated_at="2026-11-27 21:46:18", version=""),
    dict(id="V-YI-280", topic="乙项目投放预算", content="乙项目方案预算280万元，待批。",
         source="乙预算方案v2", source_id="SRC-YI", project="proj_yi", space_id="space_yi",
         status="active", active=1, knowledge_type="rule", scope="project_specific",
         tags=[], effective_date="", effective_to="", generated_at="2026-11-27 21:46:18",
         updated_at="2026-11-27 21:46:18", version=""),
    dict(id="V-GENERAL-180", topic="预算管理1", content="通用方案预算180万元，记录编号 seed1000-0042。",
         source="通用项目方案第0043号.md", source_id="SRC-GEN", project="general", space_id="space_general",
         status="active", active=1, knowledge_type="rule", scope="team",
         tags=[], effective_date="", effective_to="", generated_at="2026-11-30 19:37:32",
         updated_at="2026-11-30 19:37:32", version=""),
]

SPACES = [
    dict(space_id="space_jia", project_id="proj_jia", name="甲项目", space_type="project", role="member"),
    dict(space_id="space_yi", project_id="proj_yi", name="乙项目", space_type="project", role="member"),
]


@contextmanager
def multiturn_env():
    spaces = [dict(s) for s in SPACES]
    rows = [dict(r) for r in ROWS]

    def projects_of(u): return {"proj_jia": "member", "proj_yi": "member", "general": "member"}
    def spaces_of(u): return spaces
    def get_space(sp): return next((s for s in spaces if s["space_id"] == sp), dict(space_id=sp))
    def resolve_space(*, space_id="", project_id=""):
        if space_id:
            s = get_space(space_id)
            return s, s.get("project_id", "")
        for s in spaces:
            if s.get("project_id") == project_id:
                return s, project_id
        return dict(space_id=space_id), project_id
    def published(u, sp):
        visible = [r for r in rows if r["space_id"] == sp]
        return manifest(visible, sp)
    def load_items(u, d=""):
        allowed = {s["project_id"] for s in spaces}
        return [r for r in rows if r["project"] in allowed or r["project"] == "general"]

    patches = [
        patch("app.service.member_service.projects_of_user", side_effect=projects_of),
        patch("app.service.space_service.list_spaces_for_user", side_effect=spaces_of),
        patch("app.service.space_service.get_space", side_effect=get_space),
        patch("app.service.space_service.resolve_space", side_effect=resolve_space),
        patch("app.service.space_service.project_spaces", side_effect=lambda: spaces),
        patch("app.agent.workflow.triage._known_projects_mysql",
              return_value=[("proj_jia", "甲"), ("proj_yi", "乙")]),
        patch("app.service.knowledge_db.load_retrievable_items", side_effect=load_items),
        patch("app.service.compiled_wiki.published", side_effect=published),
        patch("app.service.wiki_release_store.denied", return_value=set()),
        patch("app.service.wiki_release_store.deleted", return_value=set()),
        patch("app.service.wiki_answers.list_answers", return_value=dict(items=[])),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield dict(rows=rows, spaces=spaces)
