"""节点 3 · verify：证据充分性判定 + 冲突检测。

这是"不简单拒答、不无依据编造"的落点。三种走向：
1. 证据充分 → sufficient=True，往下成文；
2. 证据为空 / 都是待确认 → sufficient=False，触发主动澄清（不是拒答，是给问题）；
3. 同 topic 出现多条 active 且版本不同 → 视为冲突，标记出来走澄清。
"""

from __future__ import annotations

from collections import defaultdict
import re

from app.agent.workflow.state import WorkflowState
from app.capability.retriever import tokenize
from app.model.contracts import KnowledgeItem
from app.config.settings import settings


def topic_relevant(question: str, items: list[KnowledgeItem]) -> bool:
    """问题主题是否与候选证据主题相关。

    没有这道校验时，"返点规则只有待确认条目"会被"投放预算"的 active 证据顶上，
    表现是答了、答案也有证据，但答的不是用户问的——这正是题目所说的
    "答非所问但不算幻觉"，必须靠主题对齐挡住。
    """
    q = tokenize(question)
    return any(q & tokenize(item["topic"]) for item in items)


def has_conflict(items: list[KnowledgeItem]) -> bool:
    """同主题不同正文保守提示冲突；版本号相同不代表内容一致。

    这是疑似冲突筛查，不声称已经完成语义矛盾判定。
    """
    by_topic = defaultdict(list)
    for item in items:
        if item["status"] == "active":
            if item.get("knowledge_type", "rule") == "rule":
                by_topic[item['topic']].append(item)
    for rows in by_topic.values():
        for index, a in enumerate(rows):
            for b in rows[index + 1:]:
                if a['content'].strip() == b['content'].strip():
                    continue
                if 'future' not in (a.get('wiki_phase'), b.get('wiki_phase')):
                    return True
                # 时间上不重叠的新旧规则不是冲突；重叠未来规则仍必须拦下。
                if max(a.get('effective_date', ''), b.get('effective_date', '')) < min(a.get('effective_to') or '9999-12-31', b.get('effective_to') or '9999-12-31'):
                    return True
    return False


def evaluate_evidence(
    question: str,
    evidence: list[KnowledgeItem],
    scenario: str,
    asked_project: str,
) -> dict:
    """证据裁决核心（五闸 + 主题对齐），供 verify_node 与 harness 控制流共用。

    返回 {"sufficient": bool, "clarify_reason": str, "evidence": [...]}——
    evidence 字段承载裁决对证据集的调整（主题不齐时清空，其余原样），
    两个调用方拿到同一份裁决结果，治理行为不会分叉。
    闸的顺序有意义：先身份与有无，再主题对齐，再做内容级推断闸。
    """
    if asked_project == "unknown" and not any(i["project"] == "general" for i in evidence):
        return {
            "evidence": evidence,
            "sufficient": False,
            "clarify_reason": "未识别出问题属于哪个项目，请明确项目名后再问。",
        }

    if not evidence:
        return {
            "evidence": evidence,
            "sufficient": False,
            "clarify_reason": "当前生效知识库中没有与该项目相关的证据，无法可靠回答。请说明具体规则出处。",
        }

    # 主题校验对所有检索后端生效：语义召回解决"找得到"，主题对齐解决"答得对"。
    # 向量检索可能把同项目但不同主题的材料带进候选（top_k 兜底），这里兜住答非所问。
    # 同项目/验收批次名相同不能证明在问同一笔钱。仅在双方都有明确、
    # 互斥的业务对象时剔除旁题；无标签材料仍走原裁决，不能只凭词表放行。
    money_subjects = (("退款","退费","退款审批"),("押金","保证金"),
                      ("返利","返点"),("报销","报账"),("限额","额度上限"))
    def subjects(text):
        hits = {n for n, group in enumerate(money_subjects) if any(w in text for w in group)}
        generic = len(money_subjects)-1
        return hits-{generic} if hits-{generic} else hits
    asked = subjects(question)
    if len(asked) == 1 and asked != {len(money_subjects)-1}:
        relevant = []
        for item in evidence:
            found = subjects(item['topic']+' '+item['content'])
            if not found or found & asked:
                relevant.append(item)
        if evidence and not relevant:
            return {"evidence": [], "sufficient": False,
                    "clarify_reason": "当前命中的材料与所问事项不相关。能提供对应的规则名称或文件名吗？"}
        evidence = relevant
    if not topic_relevant(question, evidence):
        return {
            "evidence": [],
            "sufficient": False,
            "clarify_reason": "现有生效证据与所问主题不相关（该主题可能只有待确认、未生效或别的项目的记录），不能据此作答。请明确具体规则。",
        }

    # 一段里可同时有“普通须三天；试点另见细则”。不能把前一分句的数字借给后一范围。
    scope = next((s for s in ("试点","普通") if s in question), "")
    if scope and any(k in question for k in ("几天","多少天")) and not any(k in question for k in ("上次","历史","经验")):
        supported = any(
            re.search(r"[0-9零一二三四五六七八九十两]+\s*(?:个工作日|个自然日|天|日)", clause)
            and (scope in clause or (scope in i["topic"] and not any(x in clause for x in ("普通","试点") if x!=scope)))
            for i in evidence if i.get("knowledge_type","rule")=="rule"
            for clause in re.split(r"[。；;！？\n]", i["content"]))
        if not supported:
            return {"evidence":[], "sufficient":False,
                    "clarify_reason":f"缺少直接规定{scope}范围期限的有效条款，请补充对应细则；不能套用其他范围的天数。"}

    # 明确限定试点的额度不能证明普通活动也适用；项目总预算也不是普通活动额度。
    if ("普通活动" in question
            and any("仅" in i["content"] and "试点活动" in i["content"] for i in evidence)
            and not any("普通活动" in i["content"] for i in evidence)):
        return {
            "evidence": evidence, "sufficient": False,
            "clarify_reason": "现有试点通知不能证明普通活动适用相同额度，请补充普通活动的预算依据。",
        }

    # 类别约束（结构完善 6.5）：问"当前规则/制度"类确定性结论时，仅历史经验(lesson)
    # 类证据不能单独支持作答——历史数值不是现行规则。约束放在证据校验环节，不仅写在 Prompt。
    _RULE_ASK = ("规则", "制度", "规定", "上限", "多少", "额度", "标准", "要求")
    _LESSON_ASK = ("经验", "教训", "案例", "复盘")
    has_rule_evidence = any(i.get("knowledge_type") == "rule" for i in evidence)
    all_lesson = evidence and all(i.get("knowledge_type", "uncategorized") == "lesson" for i in evidence)
    # 问制度时先去掉“制度”等通用词，避免无关制度与旁证拼成“充分证据”。
    formal = ("规则", "制度", "规定", "上限", "限额", "必须")
    if any(k in question for k in formal) and not any(k in question for k in _LESSON_ASK):
        def specific(s):
            for w in (*formal, "项目", "多少", "要求", "当前", "现在", "请问"):
                s=s.replace(w," ")
            return tokenize(s)
        if not any(i.get("knowledge_type","rule")=="rule" and
                   specific(question) & specific(i["topic"]) for i in evidence):
            return {"evidence":[], "sufficient":False,
                    "clarify_reason":"缺乏与所问条款直接相关的正式规则；经验或进展不能代替制度，请负责人补充依据。"}
    if (all_lesson and not has_rule_evidence
            and any(k in question for k in _RULE_ASK)
            and not any(k in question for k in _LESSON_ASK)):
        return {
            "evidence": evidence, "sufficient": False,
            "clarify_reason": "该主题目前只有历史经验类记录，不能单独作为正式规则结论引用；请确认是否有现行制度依据。",
        }

    if has_conflict(evidence):
        return {
            "evidence": evidence,
            "sufficient": False,
            "clarify_reason": "检测到同一主题存在多条生效版本，规则可能冲突，请确认以哪条为准。",
        }

    if scenario == "pending_change":
        return {
            "evidence": evidence,
            "sufficient": False,
            "clarify_reason": "所问内容在知识库中仍标记为待确认，不能当作生效规则引用。",
        }

    return {"evidence": evidence, "sufficient": True, "clarify_reason": ""}


_VERDICT_HINTS = (
    ("未识别", "unknown_project"),
    ("没有与该项目相关的证据", "no_evidence"),
    ("不相关", "topic_mismatch"),
    ("试点", "scope_overreach"),
    ("普通活动", "scope_overreach"),
    ("历史经验", "lesson_only"),
    ("冲突", "conflict"),
    ("待确认", "pending"),
    ("缺少直接规定", "insufficient_detail"),
    ("缺乏", "insufficient_rule"),
)


def _verdict_of(reason: str) -> str:
    """把澄清文案归成稳定枚举，供控制流与评测表直接读；不改文案本身。"""
    for needle, verdict in _VERDICT_HINTS:
        if needle in reason:
            return verdict
    return "clarify" if reason else "pass"


def judge_evidence(
    question: str,
    evidence: list[KnowledgeItem],
    scenario: str,
    asked_project: str,
) -> dict:
    """在共用裁决外包一层结构化字段——治理逻辑仍只有 evaluate_evidence 一份。

    新增字段（其余原样透传，旧管线/测试按 key 读取不受影响）：
    - verdict       稳定枚举：pass / no_evidence / topic_mismatch / conflict / ...
    - reason        与 clarify_reason 同源，供控制流读
    - retryable     裁决后证据为空才允许换检索面重查——与旧控制流
                    `replanable = not state["evidence"]` 严格同义，行为不变
    - clarify_hint  拒绝时说明"缺什么"，直接用既有文案，不另造话术
    """
    raw = evaluate_evidence(question, evidence, scenario, asked_project)
    sufficient = bool(raw.get("sufficient"))
    reason = raw.get("clarify_reason") or ""
    return {
        **raw,
        "verdict": "pass" if sufficient else _verdict_of(reason),
        "reason": reason,
        "retryable": not bool(raw.get("evidence")),
        "clarify_hint": reason,
    }


def verify_node(state: WorkflowState) -> dict:
    candidates = state.get("candidates", [])
    evidence = [c["item"] for c in candidates]
    verdict = evaluate_evidence(
        state["question"], evidence,
        state.get("scenario", "normal"),
        state.get("asked_project", "unknown"),
    )
    return verdict
