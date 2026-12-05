"""项目权限适配：空间仅为项目的展示别名，不再独立建表。"""
import json
from app.config.settings import ROOT
from app.service.member_service import ApiError, get_role, projects_of_user
from app.store.mysql_client import query

PUBLIC_SPACE_ID = "space_team_public"

KNOWLEDGE_TYPES: dict[str, str] = {
    "rule": "规则制度",
    "progress": "项目进展",
    "operation": "操作说明",
    "lesson": "历史经验",
    "uncategorized": "未分类",
    "feedback": "反馈",
}


def project_spaces():
    """所有项目来自成员表；显示名来自配置，无额外权限或空间表。"""
    boot = json.loads((ROOT / "config/bootstrap.json").read_text(encoding="utf-8"))
    names = {p["project_id"]: p.get("display", p["project_id"]) for p in boot.get("projects", [])}
    result = []
    for row in query("SELECT DISTINCT project_id FROM project_members ORDER BY project_id"):
        pid = row["project_id"]
        public = pid == "general"
        sid = PUBLIC_SPACE_ID if public else "space_" + (pid[5:] if pid.startswith("proj_") else pid)
        name = "团队公共空间" if public else names.get(pid, pid) + "项目空间"
        result.append(dict(space_id=sid, name=name, space_type="team_public" if public else "project",
                           project_id=None if public else pid, enabled=1))
    return result


def get_space(space_id):
    for space in project_spaces():
        if space["space_id"] == space_id:
            return space
    raise ApiError(404, "项目不存在：" + space_id)


def resolve_space(*, space_id="", project_id=""):
    if not space_id and not project_id:
        raise ApiError(400, "请指定项目")
    if space_id:
        space = get_space(space_id)
        pid = space["project_id"] or "general"
        if project_id and project_id != pid:
            raise ApiError(400, "space_id 与 project 不一致")
        return space, pid
    for space in project_spaces():
        if (space["project_id"] or "general") == project_id:
            return space, project_id
    raise ApiError(404, "项目不存在：" + project_id)




def can_publish(space, operator_id):
    return get_role(space["project_id"] or "general", operator_id) == "owner"


def can_write_candidate(space, operator_id):
    return get_role(space["project_id"] or "general", operator_id) is not None


def list_spaces_for_user(user_id):
    memberships = projects_of_user(user_id) if user_id else {}
    return [{**s, "my_role": "项目" + memberships[s["project_id"] or "general"]}
            for s in project_spaces() if (s["project_id"] or "general") in memberships]


def readable_space_ids(user_id):
    return {s["space_id"] for s in list_spaces_for_user(user_id)}

