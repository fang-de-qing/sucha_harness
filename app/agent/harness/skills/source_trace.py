"""source_trace 技能的裁决适配：把来源工具结果接进现有证据闸。

两种动作：
1. source_lookup 命中多场 → 返回澄清 + 选项（主控存 pending，等用户选）；
2. source_read 的 passages → 转成 evidence 条目（带 source_id / 锚点），
   交给 judge_evidence 同一把尺子裁决；锚点不精确的条目标注、不放大范围。

不成文、不放行：本模块只产出 evidence / clarify，回答仍由 answer_step 生成。
"""
from __future__ import annotations


def from_lookup(records: list[dict]) -> dict | None:
    """从成功的 source_lookup 记录里取状态；多场返回选项，唯一/空返回 None 交给下一工具。"""
    rec = next((r for r in records if r.get("ok") and r.get("name") == "source_lookup"
                and isinstance(r.get("data"), dict)), None)
    if not rec:
        return None
    data = rec["data"]
    status = data.get("status")
    cands = data.get("candidates") or []
    if status == "multiple" and len(cands) > 1:
        return dict(
            verdict="awaiting_selection", sufficient=False, retryable=False,
            options=[c["source_id"] for c in cands],
            choices=[dict(label=c["name"], value=c["source_id"]) for c in cands],
            clarify_reason="当天有多场来源：" + "；".join(c["name"] for c in cands) + "。请选一个。",
        )
    if status == "registry_no_topic" and cands:
        c = cands[0]
        return dict(
            verdict="no_evidence", sufficient=False, retryable=False, options=[],
            clarify_reason=(f"定位到登记记录{c['source_id']}（{c['name']}），但正文只登记文号、"
                            "未记载议题内容；没有可引用的议题材料，现有材料不足。"),
        )
    if status == "doc_number_not_found":
        return dict(
            verdict="no_evidence", sufficient=False, retryable=False, options=[],
            clarify_reason="按该文号未找到记录，现有材料不足，请核对文号或补充来源。",
        )
    if status in ("insufficient", "none") and not cands:
        return dict(
            verdict="no_evidence", sufficient=False, retryable=False, options=[],
            clarify_reason="按事件日期未找到对应来源（生成日/截止日不算会议日），现有材料不足。",
        )
    return None


def passages_to_evidence(records: list[dict], project: str, space: str) -> list[dict]:
    """把 source_read 的 passages 转成与 _record 同形的 evidence 条目。"""
    out: list[dict] = []
    for r in records:
        if not r.get("ok") or r.get("name") != "source_read":
            continue
        for p in (r.get("data") or {}).get("passages") or []:
            loc = p.get("locator") or {}
            out.append(dict(
                id=p["block_id"], topic=p["block_id"], content=p["passage"],
                source=loc.get("source_id", ""), source_id=loc.get("source_id", ""),
                source_revision_id=loc.get("source_id", ""), source_type="meeting_minutes",
                document_generated_at="", created_at="", updated_at="",
                status="active", active=True, knowledge_type="rule",
                scope="project_specific", tags=[], effective_date="", effective_to="", version="",
                space_id=space, project=project,
                start=loc.get("start"), end=loc.get("end"),
                anchor_exact=bool(p.get("anchor_exact")),
            ))
    return out
