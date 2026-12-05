"""来源原文的两步只读工具：source_lookup 定位 → source_read 取片段。

A 项授权铁律（与 wiki_explore 同源，不另造权限）：
- 身份与空间只认宿主在会话入口绑定的认证上下文（identity.require_identity），
  入参里的 viewer_id/space_id 只是 schema 兼容字段，不参与授权；
- 每次定位、取页、相邻补读都重新核验项目、发布快照、激活、删除与来源撤回；
- 「获准片段」= 发布快照 records 里 ∩ active ∩ 未删除 ∩ 来源未撤回。
  只有获准片段的正文可以出站；未激活/已删除片段覆盖的正文区间在定位阶段
  被等长空格替换，不能生成候选日期，也不能进入工具结果；
- source_read 只返回获准片段正文 + 来源 + 片段 ID + 顺序 + 定位精度，
  不再下发 before/after 整篇上下文。需要相邻正文时另起一次申请（传 block_ids）。
"""
from __future__ import annotations

import re
from pydantic import BaseModel

from app.agent.harness.tools.spec import tool

# 正文里的月日：8月29日 / 08-29 / 2 月 29 日 等，只认月日，不据此补年份。
# 生成日/截止日/提交日不是会议发生日，匹配时整段排除，不能只看月日数字。
_EVENT_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*[月\-/\.]\s*(\d{1,2})\s*日?")
_NON_EVENT = ("生成日", "生成时间", "截止日", "提交日", "提交截止", "入库日", "上传日", "生效日")


def _event_days(text: str) -> set[str]:
    """只收会议发生日月日；带生成/截止/提交等非事件标签的整段跳过。"""
    out: set[str] = set()
    for line in (text or "").splitlines():
        for m in _EVENT_DAY.finditer(line):
            prefix = line[max(0, m.start() - 16):m.start()]
            if any(tag in prefix for tag in _NON_EVENT):
                continue
            out.add(f"{int(m.group(1)):0>2}-{int(m.group(2)):0>2}")
    return out


def _visible_text(full_text: str, rows: list[dict], allowed_ids: set[str]) -> str:
    """把不可见片段覆盖的正文用等长空格遮掉：保留锚点偏移，避免跨段拼出新日期。"""
    text = full_text or ""
    chars = list(text)
    for r in rows:
        if r.get("id") in allowed_ids:
            continue
        a, b = r.get("start"), r.get("end")
        if isinstance(a, int) and isinstance(b, int) and 0 <= a < b <= len(chars):
            chars[a:b] = " " * (b - a)
    return "".join(chars)


class SourceLookupArgs(BaseModel):
    viewer_id: str = ""      # 兼容字段：不参与授权，实际身份取宿主绑定上下文
    space_id: str = ""
    source_id: str = ""      # 精确编号
    source_name: str = ""    # 名称片段
    event_month_day: str = ""  # "08-29" / "8月29日"，事件月日，非生成日
    doc_number: str = ""     # 文号：按获准片段正文定位，不靠来源标题猜
    top_k: int = 20


def _visible_space(user, space_id):
    from app.service.wiki_explore import _visible_space as visible
    return visible(user, space_id)


def _bars(space_id):
    from app.service.wiki_release_store import denied, deleted
    return denied(space_id), deleted(space_id)


def _published_records(user, space_id) -> dict:
    """当前发布快照；身份与撤回/删除屏障由 published 统一施加。"""
    from app.service.compiled_wiki import published
    return (published(user, space_id) or {}).get("records", {}) or {}


def _project_of(space_id) -> str:
    from app.service.space_service import get_space
    return get_space(space_id)["project_id"] or "general"


def _slice_rows(source_id: str, project: str) -> list[dict]:
    from app.store.mysql_client import query
    return query(
        "SELECT k.id,k.content,k.active,k.start,k.end,d.content AS full_text "
        "FROM knowledge_contents k JOIN source_documents d ON k.source_id=d.source_id "
        "WHERE k.source_id=%s AND k.project_id=%s ORDER BY k.start,k.id",
        (source_id, project))


def _allowed_rows(rows: list[dict], records: dict, revoked: set, gone: set,
                  source_id: str) -> list[dict]:
    """获准片段：发布快照内 ∩ 激活 ∩ 未删除 ∩ 来源未撤回。"""
    if source_id in revoked:
        return []
    return [r for r in rows if r["id"] in records and r["id"] not in gone
            and bool(r["active"])]


def _parse_md(s: str) -> tuple[int, int] | None:
    s = (s or "").strip()
    m = re.match(r"(\d{1,2})\D+(\d{1,2})", s)
    return (int(m.group(1)), int(m.group(2))) if m else None


def source_lookup_handler(a: SourceLookupArgs) -> dict:
    from app.store.mysql_client import query
    from app.agent.harness.tools.identity import require_identity

    viewer, space = require_identity()          # 宿主认证上下文，不信任入参
    _visible_space(viewer, space)               # 401/403 由宿主边界抛
    revoked, gone = _bars(space)
    records = _published_records(viewer, space)
    project = _project_of(space)

    rows = query(
        "SELECT d.source_id,d.name,d.source_type,d.generated_at "
        "FROM source_documents d JOIN knowledge_contents k ON k.source_id=d.source_id "
        "WHERE k.project_id=%s ORDER BY d.source_id", (project,))
    seen, sources = set(), []
    for r in rows:
        sid = r["source_id"]
        if sid in revoked or sid in seen:
            continue
        seen.add(sid)
        slices = _slice_rows(sid, project)
        allowed = _allowed_rows(slices, records, revoked, gone, sid)
        if not allowed:                         # 没有任何获准片段：标题与日期都不入候选
            continue
        full_text = slices[0]["full_text"] if slices else ""
        # 事件日期只从可见正文算：未激活/已删除片段的正文被遮掉。
        days = sorted(_event_days(_visible_text(full_text, slices, {x["id"] for x in allowed})))
        # 文号只从获准片段正文找：找到登记页与"有记录但无议题"分开报，不沿用日期话术。
        doc_hits = [x["id"] for x in allowed
                    if a.doc_number and a.doc_number in (x["content"] or "")]
        sources.append(dict(source_id=sid, name=r["name"],
                            source_type=r["source_type"],
                            generated_at=str(r["generated_at"] or ""),
                            event_days=days, allowed_blocks=[x["id"] for x in allowed],
                            doc_number_blocks=doc_hits,
                            doc_number_text=" ".join((x["content"] or "") for x in allowed
                                                     if x["id"] in doc_hits)))

    want_md = _parse_md(a.event_month_day)
    md_key = f"{want_md[0]:0>2}-{want_md[1]:0>2}" if want_md else ""
    precise = bool((a.source_id or a.source_name) and md_key)
    matched = []
    for s in sources:
        why = []
        if a.source_id and s["source_id"] == a.source_id:
            why.append("source_id")
        if a.source_name and a.source_name in (s["name"] or ""):
            why.append("name")
        if md_key and md_key in s["event_days"]:
            why.append("event_day_in_visible_content")
        if a.doc_number and s["doc_number_blocks"]:
            why.append("doc_number_in_visible_content")
        named = bool(a.source_id and "source_id" in why) or bool(a.source_name and "name" in why)
        dated = bool(md_key and "event_day_in_visible_content" in why)
        doc = bool(a.doc_number and "doc_number_in_visible_content" in why)
        hit = (named and dated) if precise else bool(why)
        if hit:
            matched.append({**s, "matched_by": why,
                            "match_evidence": "事件日期取可见正文月日；generated_at 仅为入库时间"})

    # 先按来源去重判唯一性，再分页：top_k 是显示上限，不是"只有一场"的证据。
    # 查到第二个不同来源即判多场，无需全表计数。
    total = len(matched)
    status = ("none" if total == 0 else "unique" if total == 1 else "multiple")
    if (not matched and want_md and not a.doc_number
            and not any(want_md[0] == int(d.split("-")[0])
                        for s in sources for d in s["event_days"])):
        status = "insufficient"
    # 文号查到了记录、但该记录的可见片段只有编号没有议题：单独状态，避免落日期话术。
    # "有记录但没议题"与"没找到记录"必须分开。判断只看可见正文，不依赖来源枚举
    # （不同部署的枚举值不同：夹具 registry / 生产 project_plan）。
    if a.doc_number and total == 0:
        status = "doc_number_not_found"
    elif a.doc_number and total == 1 and matched[0]["doc_number_blocks"]:
        texts = matched[0].get("doc_number_text", "")
        topic_marks = ("议题", "会议", "决定", "结论", "规则", "预算")
        if not any(m in texts for m in topic_marks):
            status = "registry_no_topic"
    limit = max(1, a.top_k)
    shown = matched[:limit]
    return dict(status=status, result_status=status, count=total, shown=len(shown),
                candidate_total=total, candidates_shown=len(shown),
                has_more=total > len(shown), candidates=shown,
                visible_sources=[c["source_id"] for c in shown],
                visible_blocks=[b for c in shown for b in c.get("allowed_blocks", [])],
                excluded_revoked=len(revoked), note="事件日期取可见正文月日，未补年份")


source_lookup = tool(
    name="source_lookup",
    capability="source_lookup",
    description="按编号/名称/正文事件月日定位来源，返回候选标题、来源标识、匹配依据及可见片段。身份与空间由宿主注入；不把生成日当开会日，不用不可见正文生成候选。",
    args=SourceLookupArgs,
)(source_lookup_handler)


class SourceReadArgs(BaseModel):
    viewer_id: str = ""
    space_id: str = ""
    source_id: str
    block_ids: list[str] = []    # 获准片段定位符，按阅读顺序；空=从游标起按原文顺序
    page_size: int = 1           # 每次读几段，控制上下文
    cursor: str = ""             # 翻页游标：上一页 next_cursor 的原样回传


def source_read_handler(a: SourceReadArgs) -> dict:
    from app.agent.harness.tools.identity import require_identity

    viewer, space = require_identity()          # 宿主认证上下文
    _visible_space(viewer, space)
    revoked, gone = _bars(space)
    if not a.source_id or a.source_id in revoked:
        return dict(ok=False, reason="source_unavailable", passages=[], skipped=[])

    project = _project_of(space)
    records = _published_records(viewer, space)
    rows = _slice_rows(a.source_id, project)
    allowed = _allowed_rows(rows, records, revoked, gone, a.source_id)
    if not allowed:
        return dict(ok=False, reason="source_unavailable", passages=[], skipped=[])
    by_id = {r["id"]: r for r in allowed}

    if a.block_ids:
        want = list(a.block_ids)                 # 相邻补读：显式申请，逐段复核
    elif a.cursor:
        ordered = [r["id"] for r in allowed]
        want = ordered[ordered.index(a.cursor) + 1:] if a.cursor in ordered else []
    else:
        want = [r["id"] for r in allowed]

    passages, skipped = [], []
    size = max(1, a.page_size)
    for bid in want:
        r = by_id.get(bid)
        if not r:                                # 不可用片段：只回 ID 与原因，不带正文
            skipped.append(dict(block_id=bid, reason="unavailable"))
            continue
        full_text = r["full_text"] or ""
        start, end = r.get("start"), r.get("end")
        exact = (isinstance(start, int) and isinstance(end, int)
                 and 0 <= start < end <= len(full_text)
                 and full_text[start:end] == r["content"])
        # 只回获准片段正文与定位符；before/after 整篇上下文一律不出站。
        passages.append(dict(block_id=bid, order=len(passages),
                             passage=r["content"], source_id=a.source_id,
                             anchor_exact=exact,
                             locator=dict(source_id=a.source_id,
                                          start=start if exact else None,
                                          end=end if exact else None)))
        if len(passages) >= size:
            break

    consumed = {p["block_id"] for p in passages} | {s["block_id"] for s in skipped}
    remaining = [b for b in want if b not in consumed]
    next_cursor = passages[-1]["block_id"] if passages and remaining else ""
    return dict(ok=True, result_status="ok" if passages else "no_allowed_blocks",
                passages=passages, skipped=skipped,
                has_more=bool(remaining), next_cursor=next_cursor,
                visible_sources=[a.source_id] if passages else [],
                visible_blocks=[p["block_id"] for p in passages],
                page_size=size,
                note="仅返回获准片段；锚点精确=逐字回指原文，否则为已核准切片正文")


source_read = tool(
    name="source_read",
    capability="source_read",
    description="按宿主绑定的身份与获准片段定位符读原文，复核发布/激活/删除/撤回后按序分页返回片段正文与定位符；不可凭单切片读整篇，相邻正文需另起申请。",
    args=SourceReadArgs,
)(source_read_handler)
