"""节点 4 · answer：只引用证据成文。

证据不足时输出"澄清问题"而不是硬答——这是赛题明确要求的：
信息模糊 / 证据不足 / 规则冲突时，通过主动澄清推进解决，
避免简单拒答或无依据编造。
"""

from __future__ import annotations

import json
import re

from app.agent.workflow.state import WorkflowState
from app.capability.llm import complete, model_role, rule_answer
from app.config.settings import backend_label, settings
from app.agent.harness.skills.prompts import (
    ANSWER_PROMPT as _SYSTEM,
    AnswerDraft,


)

_CLARIFY_PREFIX = "需要澄清："


def _clarify(reason: str) -> str:
    return f"{_CLARIFY_PREFIX}{reason}"


def validate_draft(reply, evidence):
    """只发布可逐条回查的正文；不信任自由文本澄清。"""
    draft = AnswerDraft.model_validate_json(reply,strict=True)
    if draft.类型=="澄清":
        if draft.answered or draft.证据ID or draft.正文 not in ("请明确业务对象。","请明确适用范围。","请补充金额依据。","请补充日期依据。","请补充审批依据。","请提供正式条款。"):
            raise ValueError("不允许自由文本澄清")
        return {"reply":_clarify(draft.正文),"clarify_reason":draft.正文,"backend":"guard:clarify"}
    refs=draft.证据ID
    by_id={r["id"]:r["content"] for r in evidence}
    if not draft.answered or not refs or len(refs)!=len(set(refs)) or not set(refs)<=by_id.keys() or len(by_id)!=len(evidence):
        raise ValueError("无效的证据清单")
    body=draft.正文.strip()
    if not body or re.search(r"[\[\]【】]|已提交|已为您批准",body):
        raise ValueError("空正文、内嵌引用或操作回执不允许发布")
    # 比较题自相矛盾：正文承认"无法比较/未提供/信息不足"却标"回答"，
    # 说明证据只够单侧——这类草稿不得发布，降级由规则兜底澄清。
    if re.search(r"无法比较|无法进行对比|未提供.{0,12}信息|信息不足|缺少.{0,8}(?:预算|数据|依据)|不能比较", body):
        raise ValueError("草稿自述无法比较，不得标为已回答")
    return {"reply":body+" "+" ".join(f"[{k}]" for k in refs),"backend":backend_label()+"(guard:refs)","validated_refs":refs}



async def answer_node(state: WorkflowState) -> dict:
    if not state.get("sufficient", False):
        return {
            "reply": _clarify(state.get("clarify_reason", "证据不足，请补充信息。")),
            "backend": backend_label() + "(clarify)",
        }

    evidence = [r for r in state.get("evidence", []) if r.get("status", "active") == "active" and r.get("active", True) and r.get("content")]
    if not evidence:
        return {"reply": _clarify("请提供本事项的生效条款。"), "clarify_reason":"缺少生效条款", "backend":"clarify:no-evidence"}
    ids = [i["id"] for i in evidence]
    lines = []
    context_rows = []
    for item in evidence:
        if "updated_at" in item:
            timing=(f"当前激活知识；知识更新时间：{item['updated_at']}；"
                    f"文档生成时间：{item.get('document_generated_at') or '未知'}；以上时间不是生效日期")
        else:
            timing=(f"生效区间：{item.get('effective_date') or '未标明'} 至 {item.get('effective_to') or '未设截止'}，截止日不含；"
                    + ('未来生效' if item.get('wiki_phase')=='future' else '当期依据'))
        context_rows.append({"编号":item["id"],"正文":item["content"],"来源":item["source"],"适用信息":timing})
        lines.append(f"[{item['id']}] {item['content']}（来源：{item['source']}；{timing}）")
    question = state["question"]

    if settings.llm.configured:
        try:
            with model_role("answer"):
                reply = await complete(_SYSTEM, json.dumps({"问题":question,"证据":context_rows},ensure_ascii=False))
            try:
                return validate_draft(reply,evidence)
            except (ValueError,TypeError):
                return {"reply":rule_answer(question,lines,ids),"backend":"fallback:invalid-draft->evidence"}
        except Exception:
            # 模型挂了走规则，backend 标明降级——同 my-harness 的硬规矩
            return {"reply": rule_answer(question, lines, ids), "backend": "fallback(llm-error)->rule"}

    return {"reply": rule_answer(question, lines, ids), "backend": backend_label()}
