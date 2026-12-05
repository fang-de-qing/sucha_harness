"""综述质量与验收纪律（执行文档 G4）。

- 按问法区分"精准问答"与"综述"：综述要覆盖议题/决定/后续行动三类；
- 逐项核验复用 coverage.py（不追加无关检索、缺资料只报缺项不造结论）；
- 验收固定轮数，完整保留失败轮，不挑最好一次。
"""
from __future__ import annotations

import re

from app.agent.harness import coverage

# 综述问法：明确要求总结/梳理/综述/汇总，或同时点名多类事项。
_SUMMARY_HINTS = ("总结", "综述", "梳理", "汇总", "概括", "归纳", "整体情况", "总体进展")
_MULTI_ASPECT = ("议题", "决定", "后续", "行动", "待办", "进展")


def detect_answer_mode(question: str) -> str:
    """精准问答返回 precise；综述问法返回 summary。"""
    q = question or ""
    if any(h in q for h in _SUMMARY_HINTS):
        return "summary"
    # "有哪些决定和后续行动"这类点名多类事项的，也算综述。
    hits = sum(1 for h in _MULTI_ASPECT if h in q)
    if hits >= 2:
        return "summary"
    return "precise"


def summary_plan(question: str, evidence: list[dict]) -> dict:
    """综述计划：产出三类事项的待答项并逐项核验，只针对现有证据。"""
    mode = detect_answer_mode(question)
    # 综述固定查会议三类事项（coverage 的 _MEETING_FIELDS）。
    items = coverage.build_answer_items(question, evidence)
    if mode == "summary":
        meeting = {"会议议题": "议题", "会议决定": "决定", "后续行动": "后续"}
        known = {i["aspect"] for i in items}
        for aspect, hint in meeting.items():
            if aspect not in known:
                # 用同样的判据补建三类待答项（不新增检索，只看现有证据）。
                supported = any(hint in (e.get("content") or "") for e in evidence)
                items.append(dict(
                    id=f"A{len(items)+1}", aspect=aspect, required=True,
                    status=coverage.STATUS_SUPPORTED if supported else coverage.STATUS_NOT_RETRIEVED,
                    support_ids=[e["id"] for e in evidence
                                 if hint in (e.get("content") or "") and e.get("id")],
                    locations=[]))
    cov = coverage.answer_coverage(items, "", evidence)
    return dict(mode=mode, items=items, coverage=cov)


def patch_summary(draft: str, evidence: list[dict]) -> str:
    """把草稿漏掉的确定事实按现有证据原句补回，不追加检索。"""
    plan = summary_plan("总结", evidence)
    cov = coverage.answer_coverage(plan["items"], draft, evidence)
    if cov.get("patches"):
        return coverage.apply_answer_patches(draft, cov)
    # 无结构化补丁时，直接把证据里的确定事实按原句补回（仍是现有材料）。
    extra = []
    for e in evidence:
        body = (e.get("content") or "").strip()
        ref = e.get("id", "")
        facts = coverage.determinate_facts(body)
        for fact in facts:
            if fact in draft:
                continue
            extra.append(f"{body}〔{ref}〕")
            break
    return (draft.rstrip() + "\n补充依据：" + "；".join(dict.fromkeys(extra))).strip() if extra else draft


def run_fixed_rounds(answers: list[str], n_rounds: int = 3,
                     variants: list[str] | None = None,
                     outcomes: list[bool] | None = None) -> dict:
    """固定轮数跑完，保留每一轮结果（含失败轮），不挑选最好一次。

    outcomes 由验收方按每题金标显式给出（不用文本猜对错的脆弱判据）；
    未给时按"非空即通过"的最小判据。
    """
    rounds = []
    for idx, ans in enumerate(answers[:n_rounds], 1):
        ok = outcomes[idx - 1] if outcomes and idx - 1 < len(outcomes) else bool((ans or "").strip())
        rounds.append({"round": idx, "answer": ans, "pass": bool(ok)})
    return dict(rounds=rounds, all_pass=all(r["pass"] for r in rounds),
                variants=variants or ["fixed"])
