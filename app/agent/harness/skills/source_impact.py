"""来源影响核查：明确定位后才查，返回复核清单，不更改来源。"""
import re


def plan(question, user, space):
    names = re.findall(r"《([^《》]+)》|【([^【】]+)】", question)
    revisions = re.findall(r"\brev-[0-9a-f]{12}(?![0-9a-f])", question, re.ASCII)
    if not space or len(names) + len(revisions) != 1:
        return []
    target = {"revision_id": revisions[0]} if revisions else {"source_name": "".join(names[0]).strip()}
    return [{"tool": "source_impact", "arguments": {"viewer_id": user, "space_id": space, **target}}]


def finish(state):
    results = state.get("tool_results", [])
    reason = ""
    rows = []
    if not results:
        reason = "请指定一个可读取的项目，并提供单个《来源全名》或来源编号。"
    elif not results[-1]["ok"]:
        reason = "本次核查未完成，请确认访问权限或稍后重试。"
    else:
        data = results[-1]["data"]
        if data.get("ambiguous"):
            reason = "项目中存在同名来源，请提供具体来源编号。"
        else:
            rows = [(t, rev) for rev in data["revisions"] for t in rev["topics"]]
            if not rows:
                reason = "未找到与该来源匹配的知识，请核对项目、来源全名或修订编号。"
    lines = [f"- {t['topic']} [{t['version_id']}]（{'已激活' if t.get('active', t.get('review_status')=='active') else '未激活'}）" for t, _ in rows]
    state.update(skill="source_impact", backend="skill:source_impact", sufficient=bool(rows),
                 evidence=[{"id": t["version_id"]} for t, _ in rows], clarify_reason=reason,
                 reply=("需要澄清："+reason if reason else "该来源关联以下知识，请逐项复核（未执行停用）：\n"+"\n".join(lines)))
