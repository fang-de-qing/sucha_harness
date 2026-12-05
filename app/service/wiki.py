"""按读取时刻编译已确认结论。无独立摘要缓存，不需要重建索引。"""
from datetime import date
from app.service.knowledge_db import load_retrievable_items
from app.service.space_service import KNOWLEDGE_TYPES, list_spaces_for_user
from app.service.member_service import ApiError
from app.service.ingest_service import SOURCE_TYPES

def read_wiki(user, space_id, day=None, topic=None, include_history=False, source_type=""):
    """从当前激活知识编译手册；不提供版本历史。"""
    if include_history:
        raise ApiError(410, "不再提供知识版本历史")
    if not user:
        raise ApiError(401, "需要身份")
    spaces = {s["space_id"]: s for s in list_spaces_for_user(user)}
    if space_id not in spaces:
        raise ApiError(403, "无权阅读该空间")
    space = spaces[space_id]
    if source_type and source_type not in SOURCE_TYPES:
        raise ApiError(400, "未知来源类型")
    when = (day or date.today()).isoformat()
    sections = {}
    for item in load_retrievable_items(user):
        own = item["space_id"] == space_id
        if not own:
            continue
        if topic and topic != item["topic"]:
            continue
        if source_type and item.get("source_type") != source_type:
            continue
        category = KNOWLEDGE_TYPES.get(item["knowledge_type"], "未分类")
        section = sections.setdefault(category, {}).setdefault(item["topic"], [])
        section.append(dict(结论=item["content"], 状态="已激活",
                            知识更新时间=item.get("updated_at", ""), 文档生成时间=item.get("document_generated_at", ""),
                            生效日期=item["effective_date"], 截止日期不含=item["effective_to"],
                            来源=item["source"], 来源类型=SOURCE_TYPES.get(item.get("source_type"), ("未标明来源类型",))[0],
                            来源修订=item.get("source_revision_id") or "", 证据编号=item["id"], 适用范围=item["applicable_project_id"] or "团队通用"))
    for topics in sections.values():
        for rows in topics.values():
            rows.sort(key=lambda row: (row["生效日期"], row["证据编号"]))
    return dict(空间=space["name"], 业务日期=when, 栏目=sections)


# ---------------------------------------------------------------- 知识关系图

GRAPH_MAX_NODES = 60  # 截断上限：超出部分不给节点，响应里置 truncated=true


def read_wiki_graph(user, space_id, day=None, topic="", category="", include_history=False):
    """只读关系图：主题收录当前知识，知识关联来源；保留旧响应类型名兼容前端。"""
    if include_history:
        raise ApiError(410, "不再提供知识版本历史")
    if not user:
        raise ApiError(401, "需要身份")
    spaces = {s["space_id"]: s for s in list_spaces_for_user(user)}
    if space_id not in spaces:
        raise ApiError(403, "无权阅读该空间")
    space = spaces[space_id]
    when = (day or date.today()).isoformat()

    items = load_retrievable_items(user)
    visible = []
    for item in items:
        own = item["space_id"] == space_id
        if not own:
            continue
        if topic and topic != item["topic"]:
            continue
        if category and category != item["knowledge_type"]:
            continue
        visible.append(item)

    nodes, edges = [], []
    truncated = False
    version_ids = set()
    topic_node_ids = set()

    for item in visible:
        if len(nodes) >= GRAPH_MAX_NODES:
            truncated = True
            break
        category_label = KNOWLEDGE_TYPES.get(item["knowledge_type"], "未分类")
        topic_id = f"topic:{item['space_id']}:{item['knowledge_type']}:{item['topic']}"
        if topic_id not in topic_node_ids:
            nodes.append(dict(id=topic_id, type="topic", label=item["topic"],
                              category=category_label, space_id=item["space_id"]))
            topic_node_ids.add(topic_id)
        nodes.append(dict(
            id=item["id"], type="version", label=item["topic"],
            topic_id=topic_id, phase="current",
            effective_from="", effective_to="", updated_at=item.get("updated_at", ""),
            confirmed_by=item["confirmed_by"], confirmed_at=item["confirmed_at"],
            supersedes=item["supersedes"],
        ))
        version_ids.add(item["id"])
        edges.append(dict(src=topic_id, dst=item["id"], rel="收录"))

    # 来源节点与"依据"边：版本 → revision 归并（同一来源修订多条结论共用一个节点）
    from app.store.mysql_client import query as _query
    vids = tuple(version_ids)
    if vids:
        placeholders = ",".join(["%s"] * len(vids))
        mapping = {}
        for r in _query(
            "SELECT k.id AS version_id,k.source_id AS source_revision_id,d.name AS source_locator FROM knowledge_contents k "
            "JOIN source_documents d ON d.source_id=k.source_id "
            f"WHERE k.id IN ({placeholders})",
            vids,
        ):
            mapping[r["version_id"]] = (r["source_revision_id"], r["source_locator"])
        for node in [n for n in nodes if n["type"] == "version"]:
            rev, locator = mapping.get(node["id"], ("", ""))
            if not rev:
                continue  # 来源待补：不猜测、不按文件名合并
            rev_node_id = "rev:" + rev
            if all(n["id"] != rev_node_id for n in nodes):
                nodes.append(dict(id=rev_node_id, type="revision",
                                  label=locator or rev, revision_id=rev))
            edges.append(dict(src=node["id"], dst=rev_node_id, rel="依据"))
    return dict(
        space=space["name"], space_id=space_id, as_of=when,
        include_history=bool(include_history),
        nodes=nodes, edges=edges, truncated=truncated,
        text=render_graph_text(space["name"], nodes, edges),
    )


def render_graph_text(space_name, nodes, edges):
    """图的等价文字关系列表（无障碍 / 图接口降级时也完整可读）。"""
    lines = [f"{space_name} 知识关系："]
    for e in edges:
        src = next((n for n in nodes if n["id"] == e["src"]), None)
        dst = next((n for n in nodes if n["id"] == e["dst"]), None)
        if src and dst:
            lines.append(f"· {src['label']} —{e['rel']}→ {dst['label']}")
    return lines
