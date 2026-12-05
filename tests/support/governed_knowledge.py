"""离线演示：在已识别的模拟身份下，按当前权限和业务日期读写知识。"""
from datetime import date, datetime
from uuid import uuid4

from app.capability.retriever import keyword_search


# 演示身份由调用端注入，不用于真实登录；未列出的权限一律拒绝。
MEMBERS = {
    "甲成员": ({"项目A", "general"}, set()),
    "双项目成员": ({"项目A", "项目B", "general"}, set()),
    "甲负责人": ({"项目A", "general"}, {"项目A"}),
}


def authorize(actor, project, write=False):
    grants = MEMBERS.get(actor, (set(), set()))
    if project not in grants[int(write)]:
        raise PermissionError("无此操作权限")


def search(store, actor, project, question, business_date):
    authorize(actor, project)
    day = date.fromisoformat(business_date)
    rows = [r for r in store.load() if r["project"] in (project, "general")
            and r["status"] in ("active", "deprecated")]
    eligible = [r for r in rows if date.fromisoformat(r["effective_date"]) <= day]
    replaced = {(r["project"], r["topic"], r["supersedes"]) for r in eligible}
    # 旧库只有状态和替代链。无可验证继任关系的废止条目不恢复。
    linked = {(r["project"], r["topic"], r["supersedes"]) for r in rows}
    valid = [r for r in eligible if (r["project"], r["topic"], r["id"]) not in replaced
             and (r["status"] == "active" or (r["project"], r["topic"], r["id"]) in linked)]
    return [hit["item"] for hit in keyword_search(valid, question)]


def publish(store, actor, project, previous, effective_date, content, source):
    """仅用于单写者演示库。只追加新记录，不改写旧记录的内容或状态。"""
    authorize(actor, project, write=True)
    day = date.fromisoformat(effective_date)
    old = store.by_id(previous)
    if not old or old["project"] != project:
        raise ValueError("未找到可更新的本项目版本")
    if (old["status"] != "active" or not content.strip() or not source.strip()
            or day <= date.fromisoformat(old["effective_date"])
            or any(r["supersedes"] == previous for r in store.load())):
        raise ValueError("须基于已确认的末版，提供新生效日期、正文和来源")
    new = dict(old, id=uuid4().hex, supersedes=previous, effective_date=effective_date,
               version="v" + str(int(old["version"].removeprefix("v")) + 1),
               content=content, source=source, confirmed_by=actor,
               created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f"))
    store.load().append(new)
    store.save()
    return new
