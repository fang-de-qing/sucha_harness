"""长文消融夹具：从冻结的 tasks.json 构造内存发布快照与只读 SQL 替身。

不覆盖真实数据库；模型默认走真实网关，只有数据/身份被替换。
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from tests.support.wiki_release import manifest


def build_rows(task):
    rows = []
    for s in task["sources"]:
        content = "".join(sl["content"] for sl in s["slices"])
        for sl in s["slices"]:
            pos = content.find(sl["content"])
            rows.append(dict(
                id=sl["id"], topic=sl["title"], content=sl["content"],
                active=int(bool(sl["active"])),
                status="active" if sl["active"] else "pending",
                source_id=s["source_id"], source_revision_id=s["source_id"],
                source=s["name"], source_type=s["source_type"],
                generated_at=s["generated_at"], updated_at=s["generated_at"],
                project="proj_jia", space_id="space_jia",
                knowledge_type=sl["type"], scope="project_specific", tags=[],
                effective_date="", effective_to="", version="",
                start=pos, end=pos + len(sl["content"]), full_text=content,
            ))
    return rows


def build_meta(task):
    out = []
    for s in task["sources"]:
        out.append(dict(source_id=s["source_id"], name=s["name"],
                        source_type=s["source_type"], generated_at=s["generated_at"],
                        content="".join(sl["content"] for sl in s["slices"])))
    return out


@contextmanager
def longform_env(task):
    rows = build_rows(task)
    meta = build_meta(task)
    full_text = {m["source_id"]: m["content"] for m in meta}
    active_rows = [r for r in rows if r["active"]]

    def projects_of(u): return {"proj_jia": "owner"}
    def spaces_of(u): return [dict(space_id="space_jia", project_id="proj_jia",
                                   name="甲项目", space_type="project", role="owner")]
    def get_space(sp): return dict(space_id=sp, project_id="proj_jia", name=sp)
    def resolve_space(*, space_id="", project_id=""):
        return get_space(space_id or "space_jia"), "proj_jia"
    def visible(user, sp):
        from app.service.member_service import ApiError
        if user != "u_jia" or sp != "space_jia":
            raise ApiError(403, "无权访问")
        return True
    def published(u, sp): return manifest(active_rows, sp)

    def fake_query(sql, params=()):
        q = " ".join(sql.split())
        if "FROM source_documents d JOIN knowledge_contents k" in q:
            return [dict(m) for m in meta]
        if "FROM knowledge_contents k JOIN source_documents d" in q:
            sid = params[0] if params else ""
            return [dict(r) for r in rows if r["source_id"] == sid]
        return []

    patches = [
        patch("app.service.member_service.projects_of_user", side_effect=projects_of),
        patch("app.service.space_service.list_spaces_for_user", side_effect=spaces_of),
        patch("app.service.space_service.get_space", side_effect=get_space),
        patch("app.service.space_service.resolve_space", side_effect=resolve_space),
        patch("app.service.wiki_explore._visible_space", side_effect=visible),
        patch("app.agent.workflow.triage._known_projects_mysql",
              return_value=[("proj_jia", "甲项目")]),
        patch("app.service.knowledge_db.load_retrievable_items",
              side_effect=lambda u, d="": list(active_rows)),
        patch("app.service.compiled_wiki.published", side_effect=published),
        patch("app.service.wiki_release_store.denied", return_value=set()),
        patch("app.service.wiki_release_store.deleted", return_value=set()),
        patch("app.service.wiki_answers.list_answers", return_value=dict(items=[])),
        patch("app.store.mysql_client.query", side_effect=fake_query),
    ]
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield dict(rows=rows, active_rows=active_rows, full_text=full_text)
