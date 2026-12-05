"""事项级证据覆盖：复合题只命中一部分时，识别缺哪一项。

设计纪律（与 harness 其余部分一致）：
- 纯规则、零 LLM、零外部依赖；
- 只产数据，不改治理裁决——evaluate_evidence 的"能否回答"结论不动；
- 输出供控制流决定补检索、供成文明示"待确认事项"，绝不补造事实。

判据刻意保守：只把明确分成多个疑问分句的问题当作复合题
（"几天提审、例外由谁批"），单词问题不拆，避免误伤正常提问。
"""
from __future__ import annotations

import re

from app.capability.retriever import tokenize

# 分句连接符：顿号、逗号、分号、问号——只在问题里出现多个才拆。
_SPLIT = re.compile(r"[、，,；;？\?]")


def question_aspects(question: str) -> list[str]:
    """把复合问题拆成事项列表；单项问题返回空列表（表示无需覆盖检查）。"""
    text = question.strip()
    if not text:
        return []
    parts = [p.strip() for p in _SPLIT.split(text) if p.strip()]
    # 每个片段至少要像一个独立疑问（含疑问词或问号），否则不认定为复合题。
    marker = ("几", "多少", "谁", "什么", "哪", "吗", "是否", "如何", "怎么", "?", "？")
    aspects = [p for p in parts if any(m in p for m in marker)]
    return aspects if len(aspects) >= 2 else []


# ---------------------------------------------------------------- 待答项（证据补全）
# 方案第 2 节数据契约：主控先拆"待答项"，不是预填答案。
# 状态是枚举，不是自由文本；"引用编号存在"不等于"正文支持"——
# 仍走下面 supports 的逐字/数值判据，避免把编号合法当成已支持。
STATUS_SUPPORTED = "supported"
STATUS_NOT_RETRIEVED = "not_retrieved"
STATUS_CONFLICT = "conflict"
STATUS_MATERIAL_ABSENT = "material_absent"
STATUS_NEEDS_CHOICE = "needs_choice"

_STATUSES = (STATUS_SUPPORTED, STATUS_NOT_RETRIEVED, STATUS_CONFLICT,
             STATUS_MATERIAL_ABSENT, STATUS_NEEDS_CHOICE)

# 确定事实：比例/数值/百分比/日期/金额。成文漏项只补这类可核对的原句，
# 不补主观措辞，也不把"未载"当成可补事实。
_DETERMINATE = re.compile(
    r"\d+\s*[:：]\s*\d+|\d+(?:\.\d+)?\s*%|\d+\s*万元|\d{1,2}\s*月\s*\d{1,2}\s*日"
)
# 材料明确"没有/待补"的措辞：状态判为材料未载，而不是"还没查到"。
_ABSENT = re.compile(r"(未记载|未载|待补|具体.{0,4}未|没有.{0,4}(?:金额|数值|日期|人)|无.{0,4}(?:金额|数值|日期|人))")
_MEETING_FIELDS = {"会议议题": r"议题|讨论|主题|围绕", "会议决定": r"决定|决议|议定|同意|结论",
                   "后续行动": r"跟进|负责|行动项|落实|牵头"}


def _item_supports(aspect: str, body: str) -> bool:
    """单个待答项是否被正文支持：复用 missing_aspects 的保守判据。"""
    if aspect in _MEETING_FIELDS:
        return bool(re.search(_MEETING_FIELDS[aspect], body))
    if aspect.startswith("适用条件："):
        return bool(re.search(r"(?:之前|之后|以前|以后|当日|当天|起生效|起执行|截至|不适用)", body)
                    and re.search(r"\d+月\d+日|\d{4}-\d{2}-\d{2}", body)
                    and toks_overlap(aspect.removeprefix("适用条件："), body))
    toks = tokenize(aspect)
    toks -= {"谁", "几", "多少", "什么", "哪", "吗", "是否", "如何", "怎么",
             "的", "了", "是", "在", "由"}
    if not toks:
        return False
    hay = tokenize(body)
    if not toks & hay:
        return False
    # 问会议讨论对象时，仅提到会议日期或“该项”不能消解指代。
    if re.search(r"(?:议题|主题)(?:是|有|为)?(?:什么|哪些)|(?:讨论|审议)了?(?:什么|哪些)", aspect):
        return bool(re.search(
            r"(?:议题|主题|讨论|审议|围绕)[：:为是了\s]*"
            r"(?![：:为是了\s]|该项|此项|待定|待确认|未定)[^，。；、\s]{2,}", body))
    if "谁" in aspect or "人" in aspect:
        return bool(re.search(
            r"(?:由|交给|提交给)[^，。；、]{1,18}(?:审批|批准|审核|负责|签字|跟进)"
            r"|(?:审批人|负责人|审核人)[：:是为][^，。；]{1,12}"
            r"|(?:经理|主管|总监|负责人|委员会)(?:审批|批准|审核|负责|跟进)", body))
    if re.search(r"几天|多少(?:个)?(?:工作日|天)", aspect):
        return bool(re.search(r"[零一二两三四五六七八九十百千0-9]+个?(?:工作日|天|日)", body))
    # 数值类问题（比例/占比/金额/百分比）：正文必须有可核对的确定数值，
    # 才标 supported。只出现"比例"两个字而没给数值，不算已支持——
    # 这正是 LF-02"甲方七成"被误当成 7:3 的教训。
    if re.search(r"(?:比例|占比|比率|占几成|金额|费用|预算|百分比|多少)", aspect):
        # 合并/两侧类问题必须给出合并结果或双方，单侧"甲方七成"不算支持。
        if re.search(r"(?:合并|合计|两份|两附件|双方|总共|总和)", aspect):
            return bool(_DETERMINATE.search(body)) and bool(
                re.search(r"(?:合并|合计|乙方|双方|总)", body))
        return bool(_DETERMINATE.search(body) or re.search(
            r"[零一二两三四五六七八九十百千]+\s*成|百分之[零一二两三四五六七八九十百千]+", body))
    return True


def build_answer_items(question: str, evidence: list[dict], *,
                       conflict: bool = False, needs_choice: bool = False,
                       supplement_status: dict[str, str] | None = None) -> list[dict]:
    """把问题拆成结构化待答项。每项只带所问对象，绝不写入预计数值。

    evidence 里的 id/位置只作为"支持片段与位置"记录；是否 supported 由正文判，
    不是"有编号就算支持"。supplement_status 由宿主补证后按项回写，不由模型给。
    """
    aspects = question_aspects(question) or [question.strip()]
    if re.search(r"(?:会议|会上|那次会).{0,12}(?:讲了什么|说了什么|讲了哪些|讨论了哪些内容|主要内容)|(?:总结|概括|梳理).{0,12}(?:会议|例会)", question):
        aspects = list(_MEETING_FIELDS)
    # 文档日期只是检索线索；用户把日期限定到业务动作时，还需核对适用边界。
    if re.search(r"(?:当天|当日|\d+月\d+日)(?:当天|当日)?(?:签署|签订|下单|提交|成交)", question):
        aspects.append("适用条件：" + question.strip())
    supplement_status = supplement_status or {}
    out: list[dict] = []
    for idx, aspect in enumerate(aspects, 1):
        support_ids: list[str] = []
        locations: list[dict] = []
        body_hit = False
        absent_hit = False
        for e in evidence:
            body = e.get("content") or ""
            if _item_supports(aspect, body):
                support_ids.append(e.get("id", ""))
                locations.append({
                    "id": e.get("id", ""), "source": e.get("source", ""),
                    "topic": e.get("topic", ""),
                    "locator": e.get("locator") or e.get("source_locator") or "",
                })
                body_hit = True
            elif _ABSENT.search(body) and toks_overlap(aspect, body):
                absent_hit = True
        if needs_choice:
            status = STATUS_NEEDS_CHOICE
        elif conflict and support_ids:
            status = STATUS_CONFLICT
        elif aspect in supplement_status:
            status = supplement_status[aspect]
        elif body_hit:
            status = STATUS_SUPPORTED
        elif absent_hit:
            status = STATUS_MATERIAL_ABSENT
        else:
            status = STATUS_NOT_RETRIEVED
        out.append(dict(
            id=f"A{idx}", aspect=aspect, required=True,
            status=status if status in _STATUSES else STATUS_NOT_RETRIEVED,
            support_ids=list(dict.fromkeys(x for x in support_ids if x)),
            locations=locations,
        ))
    return out


def toks_overlap(aspect: str, body: str) -> bool:
    """只判主题词是否相交；"谁/多少"等疑问词不算。"""
    toks = tokenize(aspect) - {"谁", "几", "多少", "什么", "哪", "吗", "是否",
                              "如何", "怎么", "的", "了", "是", "在", "由"}
    return bool(toks & tokenize(body))


def determinate_facts(text: str) -> list[str]:
    """从证据正文抽可核对的确定事实，用于成文漏项的原句补充。"""
    return [m.group(0) for m in _DETERMINATE.finditer(text or "")]


def answer_coverage(items: list[dict], reply: str, evidence: list[dict]) -> dict:
    """成文后逐项核对：必答项无依据要明确缺项；确定事实漏写则从原句补齐。

    只处理"已在证据里"的确定事实，不重新派 Worker 去找已有材料；
    不声称能证明任意中文改写都正确（方案第 2 节步骤 5）。
    """
    by_id = {e.get("id", ""): e for e in evidence}
    patches: list[dict] = []
    missing: list[str] = []
    for item in items or []:
        if not item.get("required"):
            continue
        status = item.get("status")
        if status == STATUS_NEEDS_CHOICE:
            continue
        if status not in (STATUS_SUPPORTED, STATUS_CONFLICT):
            missing.append(item.get("aspect", ""))
            continue
        # 只补证据原句里的确定事实；草稿已含同一事实就不动。
        for sid in item.get("support_ids") or []:
            body = (by_id.get(sid) or {}).get("content") or ""
            for fact in determinate_facts(body):
                if fact in reply:
                    continue
                patches.append(dict(item_id=item.get("id", ""), fact=fact,
                                    ref=sid, sentence=body.strip()))
    # 去重：同一事实只补一次。
    seen: set[str] = set()
    unique = []
    for p in patches:
        key = (p["fact"], p["ref"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)
    return dict(patched=bool(unique), patches=unique, missing=missing,
                miss_stage="answer" if unique else "")


def apply_answer_patches(reply: str, coverage: dict) -> str:
    """把成文漏掉的确定事实按原句补回，带合法引用；不改模型其他措辞。"""
    extra = []
    for p in coverage.get("patches") or []:
        sentence = p.get("sentence", "")
        ref = p.get("ref", "")
        if not sentence or not ref:
            continue
        if ref in reply and p.get("fact", "") in reply:
            continue
        extra.append(f"{sentence}〔{ref}〕")
    if not extra:
        return reply
    return (reply.rstrip() + "\n补充依据：" + "；".join(dict.fromkeys(extra))).strip()


def supplement_outcome_text(outcome: str, aspect: str) -> str:
    """补证结束的两类缺项话术：材料未载 vs 预算耗尽，都不猜具体值。"""
    if outcome == "not_in_materials":
        return f"已读授权材料未载{aspect}，不能据此给出具体结论。"
    if outcome == "budget_exhausted":
        return f"{aspect}尚未核实（本次读取预算已用尽），不能据此给出具体结论。"
    return f"{aspect}尚未核实，不能据此给出具体结论。"


def missing_aspects(question: str, evidence: list[dict]) -> list[str]:
    """返回没有证据支持的事项；复合题才可能非空。
    先判断主题交集；审批人与期限还必须有对应类型的事实。"""
    aspects = question_aspects(question)
    if len(aspects) < 2:
        return []
    haystacks = [(body, tokenize((e.get("topic") or "") + " " + body))
                 for e in evidence for body in [e.get("content") or ""]]
    missing: list[str] = []
    for aspect in aspects:
        toks = tokenize(aspect)
        # 去掉纯疑问词，问"谁批"时"谁"不该算覆盖信号
        toks -= {"谁", "几", "多少", "什么", "哪", "吗", "是否", "如何", "怎么", "的", "了", "是", "在", "由"}
        if not toks:
            continue
        def supports(body, hay):
            if not toks & hay:
                return False
            if "谁" in aspect:
                # 主题相同不等于给出了经办人；“审批人待确认”也不是答案。
                if re.search(r"(待确认|未确定|未指定|待定|另行通知)", body):
                    return False
                return bool(re.search(r"(?:由|交给|提交给)[^，。；、]{1,18}(?:审批|批准|审核|负责|签字)|(?:审批人|负责人|审核人)[：:是为][^，。；]{1,12}|(?:经理|主管|总监|负责人|委员会)(?:审批|批准|审核|负责)", body))
            if re.search(r"几天|多少(?:个)?(?:工作日|天)", aspect):
                return bool(re.search(r"[零一二两三四五六七八九十百千0-9]+个?(?:工作日|天|日)", body))
            return True
        if not any(supports(body, hay) for body, hay in haystacks):
            missing.append(aspect)
    return missing
