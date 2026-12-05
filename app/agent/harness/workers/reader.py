"""受限 Reader：唯一自主决策是"在授权来源内继续读哪段，或结束"。

纪律（手册第 4 节）：
- 不直连数据库、不换来源、不递归委派；只按 source_read 已经返回的 next_cursor
  申请同一来源的下一页获准片段；
- 与主控共享请求预算：最多一次委派、最多三步、字符上限；预算不足只交付已核验部分；
- 返回的是"要点 + 支持片段 + 已读范围 + 缺项 + 停止原因"，不是面向用户的最终答复；
- 主控必须重新核验定位符后才能引用，Reader 结论本身不绕过任何闸门。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 跨段指代：读到"负责该项/该事项/上述议题"但本段没有对象时，才需要补读。
_DANGLING = re.compile(r"(负责(?:该|本|上述|此)|该(?:项|事项|议题|规则)|上述(?:议题|事项|决定)|该决定)")
# 一段里出现这些才算把议题说清楚，避免把任何长文都判成需要补读。
_TOPIC = re.compile(r"(议题|决定|结论|预算|返点|押金|结算周期|比例|负责人)")

MAX_STEPS = 3            # Reader 最多补读步数（一次委派内）
MAX_CHARS = 4000         # Reader 一次委派可交给模型的正文上限


@dataclass
class ReaderBudget:
    steps: int = MAX_STEPS
    chars: int = MAX_CHARS
    delegations: int = 1


@dataclass
class ReaderResult:
    need_more: bool
    passages: list[dict] = field(default_factory=list)
    consumed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    stop_reason: str = ""
    delegated: bool = False


def decide(question: str, read_result: dict, budget: ReaderBudget) -> ReaderResult:
    """根据一次 source_read 结果决定是否补读下一页。

    只做决定，不执行工具：主控拿着 next_cursor 调 source_read，再把结果交回来。
    """
    data = read_result.get("data") or {}
    passages = data.get("passages") or []
    consumed = [p["block_id"] for p in passages]
    text = " ".join(p.get("passage", "") for p in passages)
    need = bool(data.get("has_more")) and bool(_DANGLING.search(text)) \
        and not _TOPIC.search(text.split("负责")[0] if "负责" in text else text)
    if not need:
        return ReaderResult(False, passages, consumed,
                            stop_reason="本页已覆盖议题或来源无后续获准片段")
    if budget.delegations < 1:
        return ReaderResult(False, passages, consumed, ["跨段指代未消解"], "委派次数已用尽")
    if budget.steps < 1:
        return ReaderResult(False, passages, consumed, ["跨段指代未消解"], "Reader 步数预算用尽")
    if not data.get("next_cursor"):
        return ReaderResult(False, passages, consumed, ["跨段指代未消解"], "无可用游标，无法补读")
    if sum(len(p.get("passage", "")) for p in passages) > budget.chars:
        return ReaderResult(False, passages, consumed, ["跨段指代未消解"], "读取字符预算用尽")
    return ReaderResult(True, passages, consumed, delegated=True,
                        stop_reason="跨段指代未消解，申请同一来源下一页")


def finish(question: str, pages: list[dict], budget: ReaderBudget) -> ReaderResult:
    """补读结束后的收口：列出已读范围与仍缺项，不生成最终答复。"""
    all_passages, consumed = [], []
    for page in pages:
        for p in (page.get("data") or {}).get("passages") or []:
            if p["block_id"] not in consumed:
                all_passages.append(p)
                consumed.append(p["block_id"])
    text = " ".join(p.get("passage", "") for p in all_passages)
    missing = []
    if _DANGLING.search(text) and not _TOPIC.search(text):
        missing.append("跨段指代的对象议题未在已读片段中出现")
    if len(pages) >= budget.steps and missing:
        stop = "步数预算用尽，只交付已核验部分"
    elif missing:
        stop = "授权来源内无更多片段，缺项保留"
    else:
        stop = "跨段指代已消解"
    return ReaderResult(False, all_passages, consumed, missing, stop, delegated=True)


# ---------------------------------------------------------------- 缺口补证契约
# 方案第 2 节：Reader 改成"可关闭的缺口补证执行者"，不是第二个通用 Reader。
# 委派单只带缺项/已查线索/允许来源/预算；补证返回只带原句/定位/读过范围/
# 仍缺事项/停止原因——不发布结论、不改知识、不提交确认。


def mandate_for(items: list[dict], source_id: str, cursor: str,
                budget: ReaderBudget | None = None) -> dict:
    """宿主构造委派单：身份/空间不进单，由 bind_identity 在宿主侧注入。"""
    budget = budget or ReaderBudget()
    gaps = [dict(id=i.get("id", ""), aspect=i.get("aspect", ""))
            for i in (items or []) if i.get("status") == "not_retrieved"]
    return dict(
        gaps=gaps,
        clues=dict(source_id=source_id, cursor=cursor),
        allowed=dict(source_id=source_id),
        budget=dict(steps=budget.steps, chars=budget.chars,
                    delegations=budget.delegations),
    )


def decide_supplement(mandate: dict, read_result: dict, step: int) -> dict:
    """只决定"针对哪个缺口再读一段，还是结束"；不自行换来源、不递归。

    返回 need_more/delegated/stop_reason；仍缺项只按待答项状态算，
    预算耗尽写"budget_exhausted"，绝不写成"材料未载"。
    """
    gaps = mandate.get("gaps") or []
    budget = mandate.get("budget") or {}
    if not gaps:
        return dict(need_more=False, gap="", stop_reason="无未取到的待答项")
    data = read_result.get("data") or {}
    passages = data.get("passages") or []
    text = " ".join(p.get("passage", "") for p in passages)
    # 宿主已经逐项核对过命中；这里只看"还有没有未查页"与预算。
    remaining = data.get("has_more") and bool(data.get("next_cursor"))
    if not remaining:
        return dict(need_more=False, gap="", stop_reason="授权来源内无更多未查片段")
    if step >= int(budget.get("steps", MAX_STEPS)):
        return dict(need_more=False, gap="", stop_reason="budget_exhausted")
    if sum(len(p.get("passage", "")) for p in passages) > int(budget.get("chars", MAX_CHARS)):
        return dict(need_more=False, gap="", stop_reason="budget_exhausted")
    if not text:
        return dict(need_more=False, gap="", stop_reason="上一页无可核对原文")
    return dict(need_more=True, gap=gaps[0]["id"], delegated=True,
                stop_reason="针对未取到待答项申请同一来源下一页")


def finish_supplement(mandate: dict, pages: list[dict], items: list[dict]) -> dict:
    """补证返回：原句/片段标识与定位/读过范围/仍缺项/停止原因。"""
    originals, consumed = [], []
    for page in pages:
        for p in (page.get("data") or {}).get("passages") or []:
            bid = p.get("block_id", "")
            if bid in consumed:
                continue
            consumed.append(bid)
            originals.append(dict(
                item_id="",  # 宿主按项核对后回写，不让 Worker 自己认领
                block_id=bid,
                sentence=p.get("passage", ""),
                locator=p.get("locator") or {},
                anchor_exact=bool(p.get("anchor_exact")),
            ))
    gaps = {g.get("id"): g.get("aspect", "") for g in mandate.get("gaps") or []}
    still_missing = [dict(id=i.get("id", ""), aspect=i.get("aspect", ""),
                          outcome="budget_exhausted" if len(pages) >= int(
                              (mandate.get("budget") or {}).get("steps", MAX_STEPS))
                          else "not_in_materials")
                     for i in (items or [])
                     if i.get("status") == "not_retrieved" and i.get("id") in gaps]
    stop = ("budget_exhausted" if any(x["outcome"] == "budget_exhausted" for x in still_missing)
            else ("not_in_materials" if still_missing else "gaps_resolved"))
    return dict(delegated=True, originals=originals, read_range=consumed,
                still_missing=still_missing, stop_reason=stop)
