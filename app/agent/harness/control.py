"""手写控制流：治理型 RAG 的骨架（构型来自 my-harness，纪律平移、不引 LangGraph）。

    START → triage ─┬─ 旧样例通道（无身份/无 MySQL）→ 原 pipeline
                    └─ 治理主链：
                        plan（规则通道，三道关）→ execute（工具串行，每步留痕）
                          → verify（五闸 + 主题对齐，与旧管线同一份裁决）
                          ├─ sufficient ────────────→ answer → END
                          ├─ 证据空/主题不齐 且未 replan → 换检索面重查（一轮预算）→ verify
                          └─ 其余（冲突/pending/推断闸拦下）→ 澄清出口 → END
    顶层兜底：控制流自己崩了也返回可用答复，backend 标注 fallback(workflow-error)。

为什么手写不引 LangGraph：byte-challenge 全程零外部依赖可跑是答辩加分点；
my-harness 的 graph.py 只是条件边语法糖，route 函数一样表达且更好调试。
要搬的是纪律——registry 永不抛、计划三道关、节点只写自己的键、顶层兜底。

治理闸一条不动：hard_filter 在工具内部第一道，verify 用与旧管线同一个
evaluate_evidence。改造只动骨架，不动裁决。
"""

from __future__ import annotations

import logging
import re

from app.agent.harness.planner import MAX_ROUNDS, rule_plan, replan_plan
from app.agent.harness.state import HarnessState
from app.agent.harness.tools import registry as tool_registry
from app.config import rollout
from app.config.settings import backend_label, settings
from app.service.telemetry import mark, set_root, span
from app.store.mysql_client import MysqlUnavailable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- G2 待办意图
_CANCEL_WORDS = ("取消", "暂不选择", "返回聊天", "不选择了", "算了", "跳过")


def prompt_intent(question: str, pending: dict | None) -> str:
    """判断当前回复对既有待办的动作：resume（续办）/ cancel（取消）/ keep（插话保留）。

    G2 纪律：只有用户确实在回应待办（选了选项/明确取消）才消费待办；
    插话（"那乙呢"）与换题不吞待办，待办留给后续续办。
    """
    if not pending:
        return "keep"
    q = (question or "").strip().rstrip("。！？?")
    if any(w in q for w in _CANCEL_WORDS):
        return "cancel"
    options = [str(o) for o in (pending.get("options") or [])]
    ordinal = {"第一个": 0, "第二个": 1, "第三个": 2, "第四个": 3, "第五个": 4}
    if q in ordinal and ordinal[q] < len(options):
        return "resume"
    if q in options and q:
        return "resume"
    return "keep"


def checkpoint_from_state(state: dict) -> dict:
    """从任意出口的 state 生成可续办检查点（成功/部分/澄清都调用）。

    检查点只留"接着查什么"：原任务、原技能、目标对象、主题、期间、口径、
    已答/缺项、上轮事实归属与可回查标识、待办与候选。金额与时效每轮重查，
    不在此缓存。
    """
    ctx = state.get("turn_context") or {}
    plan = state.get("turn_plan") or {}
    original = ctx.get("original_task") or state.get("raw_question") or state.get("question", "")
    skill = (plan.get("skill_id") if isinstance(plan, dict) else getattr(plan, "skill_id", "")) \
        or state.get("skill") or ctx.get("original_skill", "")
    targets = list(ctx.get("target_projects") or [])
    spaces = list(ctx.get("target_space_ids") or state.get("space_ids") or [])
    if state.get("compare_targets"):
        targets = list(state["compare_targets"])
    if state.get("space_id") and not spaces:
        spaces = [state["space_id"]]
    evidence = state.get("evidence") or []
    prior_facts = [dict(x) for x in ctx.get("fact_ownership") or []]
    # 指标来源：本轮 state → 上下文 → 原任务/还原问题里的指标词。
    # compare 澄清出口没有把 metric 放进 state，若不从原任务补，
    # 下一轮"那乙项目当前有多少"就拿不到"投放预算"，退化为泛问。
    metric = state.get("metric") or ctx.get("metric", "")
    if not metric:
        from app.agent.harness.skills import compare as _cmp
        for text in (state.get("resolved_question", ""), original):
            hits = [t for t in _cmp._METRIC_TERMS if t in str(text)]
            if hits:
                metric = max(hits, key=len)
                break
    if evidence and state.get("sufficient"):
        for e in evidence:
            prior_facts.append(dict(id=e.get("id", ""), project=e.get("project", ""),
                                    space=e.get("space_id", ""),
                                    metric=metric or e.get("topic", ""),
                                    caliber=ctx.get("caliber", "")))
    # 澄清/待确认出口：记下缺项与候选，下一轮补槽才知道继承什么。
    step = "answered"
    if state.get("verdict") in ("no_evidence", "clarify") or not state.get("sufficient"):
        compare_step = state.get("_compare_mode") or skill == "compare"
        step = "await_caliber" if compare_step else "await_missing"
    if state.get("scope_options") or state.get("choices"):
        step = "await_selection"
    candidates = []
    for c in state.get("choices") or []:
        if isinstance(c, dict):
            candidates.append(dict(id=c.get("value") or c.get("id") or "",
                                   label=c.get("label") or c.get("value") or ""))
    return dict(
        original_task=original, original_skill=skill,
        target_projects=targets, target_space_ids=spaces,
        topic=state.get("topic") or ctx.get("topic", "") or metric,
        metric=metric,
        period=state.get("period") or ctx.get("period", ""),
        caliber=state.get("caliber") or ctx.get("caliber", ""),
        answered=list(ctx.get("answered") or []),
        missing=list(state.get("missing_aspects") or ctx.get("missing") or []),
        step=step, fact_ownership=prior_facts[-10:],
        pending_id=state.get("interaction_id", "") or ctx.get("pending_id", ""),
        candidates=candidates,
        aliases=[list(x) for x in ctx.get("aliases") or []],
        version=int(ctx.get("checkpoint_version") or 0) + 1,
    )


def write_checkpoint(key, checkpoint: dict, *, expected_version=None) -> bool:
    """带版本原子写检查点；同时保留最近十轮有界摘要。"""
    from app.service import session_store
    cp = dict(checkpoint)
    # checkpoint_from_state 产出 version=上轮版本+1；测试直接传
    # checkpoint_version=上轮版本时也按同样语义递增。
    if "version" in cp:
        version = int(cp["version"] or 1)
    else:
        version = int(cp.get("checkpoint_version") or 0) + 1
    cp["version"] = version
    old = session_store.get_checkpoint(key) or {}
    history = list(old.get("history") or [])
    history.append(dict(task=cp.get("original_task", ""), skill=cp.get("original_skill", ""),
                        step=cp.get("step", "")))
    cp["version"] = version
    cp["history"] = history[-10:]
    cp["turn_no"] = len(history)
    return session_store.save_checkpoint(key, cp, expected_version=expected_version)


async def _plan_turn(state: dict, *, question: str, session_id: str, run_id: str,
                     effective_ids: list[str], scope_projects: list[str],
                     session_ctx: dict | None, registry: list[tuple[str, str]]) -> dict:
    """主控轮次规划：身份/空间校验后、裸句路由前，每轮最多一次规划。

    失败一律保留原问题与确定性规则结果，不改目标空间、不猜首空间。
    还原问题写回 state["question"] 供路由与检索使用；原话留在 raw_question
    供显示与 trace。规划来源/目标/校验结果全部留痕（第⑤节可定位）。
    """
    from app.agent.harness import planning
    from app.service import session_store

    checkpoint = session_store.get_checkpoint(session_id) if session_id else None
    ctx = planning.build_context(
        checkpoint=checkpoint, session_ctx=session_ctx, question=question,
        selected_spaces=effective_ids, scope_projects=scope_projects)
    ctx["aliases"] = [list(x) for x in registry]
    ctx["visible_spaces"] = list(effective_ids)
    from app.agent.harness.skills.catalog import summaries
    registered = summaries()
    skills = [skill.name for skill in registered]
    ctx["skill_descriptions"] = {skill.name: skill.description for skill in registered}
    try:
        plan = await planning.aresolve_turn(
            question, context=ctx, visible_spaces=effective_ids, skills=skills)
    except Exception as exc:
        logger.warning("轮次规划异常，保留原问题：%s", exc)
        plan = planning.resolve_turn(question, context=ctx, visible_spaces=effective_ids,
                                     skills=skills)

    state["turn_context"] = ctx
    state["turn_plan"] = plan.model_dump()
    state["plan_source"] = plan.plan_source
    state["raw_question"] = question
    state["resolved_question"] = plan.resolved_question
    state["plan_target_space_ids"] = list(plan.target_space_ids)
    state["plan_target_projects"] = list(plan.target_projects)
    state["plan_focus_refs"] = list(plan.focus_refs)
    with span("control.plan_turn", action="plan_turn", skill_id=plan.skill_id,
              plan_source=plan.plan_source, turn_type=plan.turn_type,
              target_space_ids=list(plan.target_space_ids),
              target_projects=list(plan.target_projects),
              focus_refs=list(plan.focus_refs)):
        pass
    return plan


def _build_interaction(state: dict, route: str, session_id: str, run_id: str) -> dict | None:
    """从本轮裁决构造统一交互对象（G3）；无澄清/无候选时返回 None。"""
    if not session_id or route not in ("clarify", "conflict", "partial") or rollout.is_shadow():
        return None
    from app.agent.harness import interaction as ix
    choices = state.get("choices") or []
    norm = [(c.get("value") or c.get("id") or c.get("label"), c.get("label") or c.get("value"))
            for c in choices if isinstance(c, dict)]
    if not norm:
        # 无候选：只问一个具体问题（澄清原因），仍给可文本回复的交互。
        prompt = state.get("clarify_reason") or state.get("reason") or "请补充信息"
        if not prompt:
            return None
        return ix.build("slot_fill", prompt, [], run_id)
    kind = "source" if any(str(c[0]).startswith("SRC-") for c in norm) else "scope"
    return ix.build(kind, state.get("clarify_reason") or "请选择", norm, run_id)


# ---------------------------------------------------------------- 动态参数（步间依赖）


def _lookup_path(root, parts: list[str]):
    """按点分路径走嵌套 dict/list；走不通返回 None。"""
    cur = root
    for p in parts:
        if isinstance(cur, list):
            try:
                cur = cur[int(p)]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            cur = cur.get(p)
        else:
            return None
        if cur is None:
            return None
    return cur


def _resolve_dynamic_args(arguments: dict, tool_results: list[dict]) -> dict | None:
    """解析 @prev.* 动态参数：从上一个成功工具的结果里确定性取值。

    取不到值返回 None——该步骤被跳过并留痕，绝不带着半解析的参数执行
    （那等于给工具喂垃圾，而工具层契约的意义就是不喂垃圾）。
    """
    prev = next((r for r in reversed(tool_results) if r.get("ok") and r.get("data")), None)
    resolved: dict = {}
    for k, v in arguments.items():
        if isinstance(v, str) and v.startswith("@prev."):
            if prev is None:
                return None
            val = _lookup_path(prev, v[len("@prev."):].split("."))
            if val is None or val == "":
                return None
            resolved[k] = val
        else:
            resolved[k] = v
    return resolved


# ---------------------------------------------------------------- 三段纯函数


def triage_step(state: HarnessState) -> HarnessState:
    """识别项目与场景。复用旧 triage 的识别函数（同一把尺子，行为不分叉）。"""
    from app.agent.workflow.triage import _known_projects_mysql, detect_project, detect_scenario

    known = _known_projects_mysql()
    state["asked_project"] = detect_project(state["question"], known)
    state["scenario"] = detect_scenario(state["question"])
    state["source"] = "mysql"
    return state


async def execute_step(state: HarnessState) -> HarnessState:
    """按计划串行调工具，每步一条 ToolResult 留痕（跨轮累计）。

    registry.invoke 永不抛异常（工具层契约），这里不需要 try——
    失败已经是一条 ok=False 的记录，verify 与评测表自己会看。
    计划里的 @prev.* 参数在执行时解析；解析不了就跳过该步并留痕
    （DynamicArgUnresolved），不喂半解析的参数给工具。
    """
    for step in state.get("plan") or []:
        args = _resolve_dynamic_args(step.get("arguments") or {},
                                     state.get("tool_results") or [])
        if args is None:
            state.setdefault("tool_results", []).append({
                "name": step.get("tool", "?"), "ok": False,
                "error_type": "DynamicArgUnresolved", "retryable": False,
                "duration_ms": 0, "data": None,
            })
            continue
        record = await tool_registry.invoke(step["tool"], args)
        state.setdefault("tool_results", []).append(record.model_dump())
    state["rounds"] = state.get("rounds", 0) + 1
    return state


def _retrieval_result(record: dict) -> bool:
    spec = tool_registry.get(record.get("name", ""))
    capability = record.get("capability") or getattr(spec, "capability", "")
    return bool(record.get("ok") and capability in ("retrieval", "retrieval_fallback"))


def _aggregate(results: list[dict]) -> tuple[list[dict], list[dict]]:
    """从成功的 Wiki 主题导航或知识检索聚合原始证据与过滤留痕。
    工具失败不贡献证据也不贡献澄清话术——话术由 verify 的闸给。"""
    evidence: list[dict] = []
    filtered: list[dict] = []
    for r in results:
        if _retrieval_result(r):
            data = r.get("data") or {}
            for c in data.get("candidates") or []:
                if not any(i['id'] == c['item']['id'] for i in evidence):
                    evidence.append(c["item"])
            filtered.extend(data.get("filtered_out") or [])
    return evidence, filtered


_AMOUNT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:万元|亿元|元|万)")
_AMOUNT_ASK = re.compile(r"(多少|金额|预算是|预算为|多少钱)")


def _amount_gate(state: dict, evidence: list[dict]) -> dict:
    """问金额但证据正文没有金额数值时，不得把决定/执行人/编号当成金额答复。

    这是一个指标—数值闸：检索命中了预算决议不等于拿到了金额；若正文只写
    "同意、由谁执行、编号"，成文层只能复述这些字段，用户看到的仍是错指标。
    返回 None 表示不由本闸裁决；否则给 no_evidence + 具体澄清原因。
    """
    question = str(state.get("question", ""))
    metric = str(state.get("metric") or state.get("caliber") or "")
    asks_amount = bool(_AMOUNT_ASK.search(question) or "金额" in metric)
    if not asks_amount or not evidence:
        return dict(sufficient=True)
    if any(_AMOUNT_RE.search(str(e.get("content", ""))) for e in evidence):
        return dict(sufficient=True)
    project = state.get("asked_project") or ""
    name = "乙项目" if project == "proj_yi" else ("甲项目" if project == "proj_jia" else "该项目")
    # 口径词（已批/当前）不是指标；缺指标时默认问的是投放预算，
    # 澄清必须说清"缺哪种预算金额"，不能只说"缺金额"让用户无从补。
    topic = state.get("metric") or "投放预算"
    reason = f"当前生效资料没有{name}{topic}的金额依据，只有决议或执行人记录，请补充金额。 "
    return dict(sufficient=False, verdict="no_evidence", evidence=[],
                clarify_reason=reason.strip(), reason=reason.strip(), retryable=False)


def _rehydrate_ownership(state: dict, evidence: list[dict]) -> list[dict]:
    """归属追问按上轮绑定的证据 ID 回读条目，补齐当轮检索未召回的缺口。

    "这笔钱是哪个项目的？"问的是上一轮已采用的那一笔事实，不该重新检索——
    还原问题措辞变化会让检索召不到，此时若只做过滤会得到空证据 → no_evidence。
    回读仍受权限约束（load_retrievable_items 按 user 过滤），只取绑定的 ID，
    项目/空间不符的不补，避免越权或张冠李戴。
    """
    wanted = [i for i in (state.get("ownership_refs") or []) if i]
    if not wanted:
        return evidence
    have = {e.get("id") for e in evidence}
    missing = [i for i in wanted if i not in have]
    if not missing:
        return evidence
    try:
        from app.service.knowledge_db import load_retrievable_items
        allowed = {r["id"]: r for r in load_retrievable_items(state.get("user_id", ""))}
    except Exception:
        return evidence
    out = list(evidence)
    want_project = state.get("ownership_project", "")
    spaces = set(state.get("space_ids") or ([state["space_id"]] if state.get("space_id") else []))
    for rid in missing:
        item = allowed.get(rid)
        if not item:
            continue  # 已撤回/无权限：不补，交由后续权限闸澄清
        proj = item.get("project", "")
        sp = item.get("space_id", "")
        if want_project and proj and proj != want_project:
            continue
        if spaces and sp and sp not in spaces:
            continue
        out.append(dict(item))
    return out


def _compare_verdict(evidence: list[dict], targets: list[str] | None = None,
                     unselected: list[str] | None = None) -> dict:
    """比较分支裁决：只有用户点名的每一侧都有同口径生效证据才 pass。

    旧实现只数不同 project 数量：勾甲乙丙只问甲乙时，拿丙补乙会误判 pass；
    equal 与"当前 vs 方案"也照样放行。这里把"两侧齐备"和"可比"分开——
    缺侧 → no_evidence；齐备但口径/期间/单位未对齐 → available 但不可排名，
    由 compare.decide 返回 None，成文阶段不注入数值结论。
    """
    active = [e for e in evidence
              if e.get("status", "active") == "active" and e.get("active", True)]
    if targets is not None:
        # 只认用户点名的侧；第三侧的证据既不能补缺，也不改变裁决。
        # 空列表是显式"点名对象都不在已选范围"，不能再回退到证据里的项目。
        wanted = [p for p in targets if p and p != "general"]
        if len(wanted) < 2:
            if unselected:
                names = "、".join(unselected)
                reason = (f"你点名的{names}项目不在当前勾选的空间范围内；"
                          f"如你有权限，请扩选后重新提问，否则按权限边界不提供其数据。")
            else:
                reason = "比较所需的各侧项目不足，请确认要比较的项目范围。"
            return dict(evidence=[], sufficient=False, verdict="no_evidence",
                        clarify_reason=reason, reason=reason, retryable=False)
        missing = [p for p in wanted
                   if not any((e.get("project") or "") == p for e in active)]
        if missing:
            reason = ("比较所需的各侧证据不齐（缺："
                      + "、".join(missing) + "），请确认要比较的项目范围。")
            return dict(evidence=[], sufficient=False, verdict="no_evidence",
                        clarify_reason=reason, reason=reason, retryable=False)
        projects = set(wanted)
    else:
        projects = {e.get("project") or "" for e in active}
        projects.discard("")
        projects.discard("general")
        if len(projects) < 2:
            reason = "比较所需的双侧证据不足（仅查到单一项目），请确认要比较的项目范围。"
            return dict(evidence=[], sufficient=False, verdict="no_evidence",
                        clarify_reason=reason, reason=reason, retryable=False)
    scoped_evidence = [e for e in active if (e.get("project") or "") in projects]
    return dict(evidence=scoped_evidence, sufficient=True, verdict="pass",
                reason="比较指定各侧均有生效证据，可比性由比较规则裁决", retryable=False)


def verify_step(state: HarnessState) -> dict:
    """证据裁决：与旧管线同一个 evaluate_evidence（治理不分叉）。

    state["evidence"] 以裁决后的集合为准——主题闸清空证据时，
    对外留痕也同步为空，评测表不会把"召回了但被拦下"的条目当成引用。
    """
    from app.agent.workflow.verify import judge_evidence

    records = state.get("tool_results") or []
    # 来源追溯：lookup 多场/无命中直接澄清；read 的切片转成证据再走闸门。
    if state.get("_source_mode"):
        from app.agent.harness.skills import source_trace
        gate = source_trace.from_lookup(records)
        if gate:
            state.update(evidence=[], sufficient=False, retryable=False,
                         verdict=gate["verdict"], clarify_reason=gate["clarify_reason"],
                         reason=gate["clarify_reason"], missing_aspects=[], filtered_out=[],
                         **({"scope_options": gate["options"], "choices":gate.get("choices", [])} if gate["options"] else {}))
            # 返回给主控的 verdict 也必须带 scope_options：主控靠它把"实际展示的
            # 候选项"存入会话，第二轮"第二个"才按真实顺序续办，不注入答案。
            return {**gate, **({"scope_options": gate["options"]} if gate["options"] else {})}
        evidence = source_trace.passages_to_evidence(
            records, state.get("asked_project", ""), state.get("space_id", ""))
        filtered = []
    else:
        evidence, filtered = _aggregate(records)
    # 上轮事实归属追问：只认被绑定的证据条目，禁止同金额的通用资料顶替。
    # 这是检索层项目隔离之外的第二道闸——按 project 检索仍可能召回 general
    # 同值条目，归属问题要的是"这笔钱本身"，必须在裁决前收窄。
    if state.get("ownership_refs"):
        wanted = set(state["ownership_refs"])
        evidence = _rehydrate_ownership(state, evidence)
        evidence = [e for e in evidence if e.get("id") in wanted]
        filtered = list(filtered) + [dict(id=e.get("id", ""), reason="ownership_mismatch")
                                      for e in _aggregate(records)[0] if e.get("id") not in wanted]
    from app.agent.harness.scope import scoped
    partition=scoped(state["question"],evidence)
    if partition and state.get('expected_scope') not in (None,partition[0]):
        partition=None
    if partition:
        topic,options,matching=partition
        if matching is None:
            reason='你问的是“'+topic+'”的哪种适用范围：'+'还是'.join(options)+'？'
            state.update(evidence=[],sufficient=False,clarify_reason=reason,reason=reason,
                         verdict='awaiting_selection',retryable=False,missing_aspects=[],filtered_out=filtered)
            return dict(sufficient=False,retryable=False,scope_options=options,topic=topic)
        evidence=matching
    elif state.get('expected_scope'):
        # 显式续办不能借用失效标签、别的主题或未标范围的条款。
        evidence=[]
    state["filtered_out"] = filtered
    if state.get("_compare_mode"):
        # 比较模式：两侧同主题本就应并存，不触发同主题冲突闸。
        # 只认用户点名且已勾选的侧；第三侧证据不能补缺侧。
        from app.agent.harness.skills import compare as _cmp
        resolution = _cmp.resolve_targets(
            state["question"], state.get("scope_projects") or [])
        targets = resolution["targets"]
        state["compare_targets"] = targets
        state["compare_named"] = resolution["named"]
        state["compare_unselected"] = resolution["unselected"]
        unselected_names = [resolution["labels"].get(pid, pid)
                            for pid in resolution["unselected"]]
        verdict = _compare_verdict(evidence, targets=targets,
                                   unselected=unselected_names)
        if verdict["sufficient"]:
            # 并列事实查询（分别/各是多少）只要两侧证据齐备就放行：结论由 LLM
            # 逐侧列事实，decide 返回 None 是预期的（没有大小关系）。
            # 只有高低排名才强制要规则结论：指标绑定失败、口径/期间/单位/
            # 同侧多值未对齐时 decide 返回 None，必须在裁决层转澄清，不能等
            # 成文让 LLM 自由比。
            if not _cmp.is_ranking(state["question"]):
                state["_parallel_compare"] = True
            else:
                conclusion = _cmp.decide(state["question"], verdict["evidence"], targets=targets)
                if conclusion:
                    state["compare_conclusion"] = conclusion
                else:
                    detail = _cmp.incomparable_detail(
                        state["question"], verdict["evidence"], targets=targets,
                        labels=resolution["labels"])
                    reason = detail or (
                        "比较所需各侧虽都有依据，但数值无法绑定到所问指标，"
                        "或指标口径、期间、单位未对齐，或同一侧存在多个不同数值，"
                        "暂不能排出高低。请明确要比较的指标、口径与期间。")
                    verdict = dict(evidence=[], sufficient=False, verdict="no_evidence",
                                   clarify_reason=reason, reason=reason, retryable=False)
    elif state.get("_source_mode") and evidence:
        # 原文切片走引用回放，不走现行规则的主题闸：切片的 topic 是 block_id，
        # 与问题主题（"预算""怎么写的"）本就不同域，judge_evidence 必判
        # topic_mismatch。锚点已在 source_read 逐字核对，这里只确认切片存在。
        verdict = dict(evidence=evidence, sufficient=True, verdict="pass",
                       reason="来源切片锚点已核对，交引用回放",
                       retryable=False, filtered=filtered)
    else:
        # 归属追问已按证据 ID 锁定"上一轮那笔事实"（见 _rehydrate_ownership），
        # 主题相关性无需再从问题文字推断——还原问题只有"该事项"没有主题词，
        # judge_evidence 会因 topic_relevant 失败误判 topic_mismatch。
        # 用回读证据的 topic 补全判题问题，与 _source_mode 的锚点核对同构。
        judge_q = state["question"]
        if state.get("ownership_refs") and evidence:
            topic = next((e.get("topic") for e in evidence if e.get("topic")), "")
            if topic and topic not in judge_q:
                judge_q = f"{topic} {judge_q}"
        verdict = judge_evidence(
            judge_q, evidence,
            state.get("scenario", "normal"),
            state.get("asked_project", "unknown"),
        )
    # 金额闸：问金额但证据只有"决定/执行人/编号"时，不得复述成预算金额答复。
    # 只在裁决 pass 后生效；前面已判 no_evidence 的保持原澄清原因。
    if verdict.get("sufficient") and not state.get("_source_mode"):
        amount = _amount_gate(state, verdict["evidence"])
        if not amount.get("sufficient"):
            verdict = {**verdict, **amount}
    state["evidence"] = verdict["evidence"]
    state["sufficient"] = verdict["sufficient"]
    state["clarify_reason"] = verdict.get("clarify_reason", "")
    # 结构化裁决：控制流只读 retryable，评测表直接读 verdict/reason。
    state["verdict"] = verdict.get("verdict", "")
    state["reason"] = verdict.get("reason", "")
    state["retryable"] = verdict.get("retryable", False)
    # P1 事项覆盖：复合题只命中一部分时记录缺项，控制流据此补查一次。
    # 这是"数据"不是新裁决——sufficient 仍由 evaluate_evidence 决定，
    # 缺项不会把已覆盖的证据降级成澄清，也不允许补造事实。
    from app.agent.harness.coverage import missing_aspects
    state["missing_aspects"] = missing_aspects(state["question"], state["evidence"])
    return verdict


async def _reader_loop(state: HarnessState, question: str, user_id: str, space_id: str) -> None:
    """受限 Reader 补读：只读同一来源下一页，最多 MAX_STEPS 步、一次委派。

    与主控共享预算；轨迹写回 state，供 trace 核查页序、调用步数与停止原因。
    不自主换来源、不递归委派，结论不绕过 verify 的引用回放。
    """
    from app.agent.harness.workers import reader

    budget = reader.ReaderBudget()
    pages: list[dict] = []
    trace: list[dict] = []
    reads = [r for r in state.get("tool_results", [])
             if r.get("name") == "source_read" and r.get("ok")]
    if not reads:
        state["reader_trace"] = [dict(step=0, delegated=False, stop_reason="无可读来源")]
        return
    current = reads[-1]
    data = current.get("data") or {}
    sid = (data.get("passages") or [{}])[0].get("source_id") or ""
    # 首页即是一页；后续按游标推进，页序不允许重复。
    pages.append(current)
    for step in range(1, budget.steps + 1):
        with span("reader.decide", action="decide", page=step,
                  allowed_source=sid, budget_steps_left=budget.steps - step + 1,
                  budget_chars=budget.chars, budget_delegations=budget.delegations) as dspan:
            decision = reader.decide(question, current, budget)
            dspan.update(need_more=decision.need_more,
                         consumed_blocks=decision.consumed,
                         missing=decision.missing,
                         stop_reason=decision.stop_reason)
        trace.append(dict(step=step, delegated=decision.delegated,
                          need_more=decision.need_more,
                          consumed=decision.consumed, stop_reason=decision.stop_reason))
        if not decision.need_more:
            final = reader.finish(question, pages, budget)
            state["reader_result"] = dict(
                delegated=bool(decision.delegated), consumed=final.consumed,
                missing=final.missing, stop_reason=decision.stop_reason,
                steps=len(pages))
            break
        if not sid or not data.get("next_cursor"):
            break
        with span("reader.read_next", action="read_next", page=step + 1,
                  allowed_source=sid, cursor=data["next_cursor"], page_size=1) as rspan:
            rec = await tool_registry.invoke("source_read", {
                "viewer_id": user_id, "space_id": space_id, "source_id": sid,
                "block_ids": [], "page_size": 1, "cursor": data["next_cursor"],
            })
            record = rec.model_dump()
            rspan.update(result_status="ok" if record.get("ok") else (record.get("error_type") or "error"),
                         returned_blocks=[p.get("block_id", "") for p in (record.get("data") or {}).get("passages") or []],
                         has_more=bool((record.get("data") or {}).get("has_more")))
        state.setdefault("tool_results", []).append(record)
        if not record.get("ok"):
            trace[-1]["stop_reason"] = "补读工具失败"
            break
        pages.append(record)
        current = record
        data = current.get("data") or {}
    final = reader.finish(question, pages, budget)
    state["reader_trace"] = trace
    state["reader_result"] = dict(
        delegated=final.delegated, consumed=final.consumed,
        missing=final.missing, stop_reason=final.stop_reason,
        steps=len(pages))
    with span("reader.finish", action="finish", pages_read=len(pages),
              returned_refs=final.consumed, missing=final.missing,
              stop_reason=final.stop_reason, budget_steps_used=len(pages)):
        mark(reader_stop_reason=final.stop_reason)


async def _supplement_loop(state: HarnessState, question: str,
                           user_id: str, space_id: str,
                           answer_items: list[dict]) -> None:
    """缺口补证：按待答项决定的未取到项，在同一授权来源内补读，最多一次委派。

    与旧 Reader 的区别：不是靠"该项"关键词触发，也不是固定读下一页；
    委派单只带缺项与预算，返回只带原句/定位/仍缺项。宿主逐项核对后才合并，
    且只补"未取到"的项，不覆盖主控已有依据。
    """
    from app.agent.harness.workers import reader
    from app.agent.harness.coverage import (build_answer_items, STATUS_NOT_RETRIEVED,
                                            STATUS_SUPPORTED, supplement_outcome_text)

    budget = reader.ReaderBudget()
    reads = [r for r in state.get("tool_results", [])
             if r.get("name") == "source_read" and r.get("ok")]
    if not reads:
        state["supplement"] = dict(delegated=False, stop_reason="无可读来源")
        return
    current = reads[-1]
    data = current.get("data") or {}
    sid = ((data.get("passages") or [{}])[0].get("source_id") or "")
    mandate = reader.mandate_for(answer_items, sid, data.get("next_cursor") or "", budget)
    pages: list[dict] = []
    trace: list[dict] = []
    for step in range(1, budget.steps + 1):
        with span("supplement.decide", action="decide", step=step,
                  gaps=[g["id"] for g in mandate["gaps"]]) as dspan:
            decision = reader.decide_supplement(mandate, current, step)
            dspan.update(need_more=decision["need_more"],
                         stop_reason=decision["stop_reason"])
        trace.append(dict(step=step, gap=decision.get("gap", ""),
                          need_more=decision["need_more"],
                          stop_reason=decision["stop_reason"]))
        if not decision["need_more"]:
            break
        with span("supplement.read_next", action="read_next", step=step,
                  source_id=sid, cursor=data.get("next_cursor", "")) as rspan:
            rec = await tool_registry.invoke("source_read", {
                "viewer_id": user_id, "space_id": space_id, "source_id": sid,
                "block_ids": [], "page_size": 1,
                "cursor": data.get("next_cursor", ""),
            })
            record = rec.model_dump()
            rspan.update(result_status="ok" if record.get("ok") else "error",
                         returned_blocks=[p.get("block_id", "") for p in
                                          (record.get("data") or {}).get("passages") or []])
        state.setdefault("tool_results", []).append(record)
        if not record.get("ok"):
            trace[-1]["stop_reason"] = "补读工具失败"
            break
        pages.append(record)
        current = record
        data = current.get("data") or {}

    returned = reader.finish_supplement(mandate, pages, answer_items)
    # 宿主逐项核对：只把锚点精确、定位在允许来源内的原句并回证据，
    # 且只认领"未取到"的项；不覆盖主控已有依据。
    allowed = set(mandate.get("allowed", {}).get("source_id", "").split())
    merged: list[dict] = []
    for original in returned["originals"]:
        loc = original.get("locator") or {}
        bid = original.get("block_id", "")
        if not original.get("anchor_exact") or loc.get("source_id") not in allowed:
            continue
        if any(e.get("id") == bid for e in state.get("evidence", [])):
            continue
        merged.append(dict(
            id=bid, topic=bid, content=original["sentence"],
            source=loc.get("source_id", ""), status="active", active=True,
            locator=loc, supplement=True,
        ))
    state.setdefault("evidence", []).extend(merged)
    state["answer_items"] = build_answer_items(
        question, state.get("evidence", []),
        conflict=state.get("verdict") == "conflict",
    )
    unresolved = [x for x in state["answer_items"] if x["status"] == STATUS_NOT_RETRIEVED]
    # 最终裁决以宿主复核后的缺项为准，而不是委派前的旧清单。
    stop = "gaps_resolved"
    if unresolved:
        stop = ("read_unavailable" if trace and trace[-1]["stop_reason"] == "补读工具失败"
                else "budget_exhausted" if data.get("has_more")
                else "not_in_materials")
    notes = [supplement_outcome_text(stop, x["aspect"]) for x in unresolved]
    state["supplement"] = dict(
        delegated=True, steps=len(pages), trace=trace,
        stop_reason=stop,
        added_refs=[x["id"] for x in merged],
        read_range=returned["read_range"],
        still_missing=[x["aspect"] for x in unresolved],
        notes=notes,
    )
    with span("supplement.finish", action="finish", steps=len(pages),
              added_refs=len(merged), stop_reason=stop,
              unresolved=len(unresolved)):
        pass


async def answer_step(state: HarnessState) -> HarnessState:
    """成文：复用旧 answer_node（只引用证据，模型挂了规则兜底）。"""
    from app.agent.workflow.answer import answer_node

    # 点名对象未勾选：规则层已判无证据，直接回澄清话术，不交给 LLM 自由成文。
    if state.get("_compare_mode") and state.get("compare_unselected"):
        reason = state.get("clarify_reason") or "请扩选后再比较你点名的项目。"
        state.update(reply=reason, backend="clarify:unselected-targets",
                     sufficient=False, evidence=[])
        return state
    # 比较模式：大小关系由规则算好，作为确定性结论注入，LLM 只负责说成人话。
    # 并列事实查询（分别/各是多少）无大小关系，跳过排名注入，由 LLM 逐侧列事实。
    # 口径不一致（缺一侧数据）时不排名，退回缺项澄清。
    if state.get("_compare_mode") and state.get("evidence") and not state.get("_parallel_compare"):
        from app.agent.harness.skills import compare
        conclusion = compare.decide(state["question"], state["evidence"],
                                    targets=state.get("compare_targets"))
        if conclusion:
            state["compare_conclusion"] = conclusion
            state["reason"] = (state.get("reason") or "") + "；比较结论由规则计算"

    from app.agent.harness.coverage import question_aspects
    missing = state.get("missing_aspects") or []
    question = state["question"]
    if state.get("verdict") == "conflict":
        from collections import defaultdict
        from app.agent.workflow.verify import has_conflict
        groups = defaultdict(list)
        for row in state.get("evidence", []):
            groups[row["topic"]].append(row)
        for topic, rows in groups.items():
            pair = next(((a,b) for i,a in enumerate(rows) for b in rows[i+1:]
                         if has_conflict([a,b])), None)
            if not pair:
                continue
            lines = ["“"+topic+"”有两条不同的现行表述，暂不能选定其一："]
            # 与检索层同口径：更新时间降序，同刻按 id 降序；缺失时间记“未知”。
            for r in sorted(pair, key=lambda x: (x.get("created_at") or "", x["id"]), reverse=True):
                stamp = r.get("created_at") or "未知"
                lines.append(f"• {r['content']}〔{r.get('source') or topic}，{r['id']}，更新时间：{stamp}〕")
            lines.append("建议负责人核对适用范围或替代关系；尚未提交确认。可在本对话回复“请负责人确认”。")
            state.update(reply="\n".join(lines),backend="clarify:conflict-evidence")
            return state
    records = state.get('tool_results') or []
    if records and all(not r.get('ok') or any(
            f.get('reason')=='host_recheck_unavailable' for f in (r.get('data') or {}).get('filtered_out',[]))
            for r in records):
        reason = "本轮检索工具未能完成查询，不能据此判断没有相关规定。请稍后重试。"
        state.update(reply=reason,clarify_reason=reason,sufficient=False,
                     verdict="retrieval_unavailable",backend="fallback:retrieval-unavailable")
        return state
    if missing:
        covered = [a for a in question_aspects(question) if a not in missing]
        if not covered:
            reason = "现有生效证据未覆盖：" + "、".join(missing)
            state.update(reply="需要澄清：" + reason, clarify_reason=reason,
                         sufficient=False, backend="clarify:missing-aspects")
            return state
        question = "、".join(covered)
    out = await answer_node({
        "question": question,
        "sufficient": state.get("sufficient", False) and state.get("verdict","pass")=="pass",
        "clarify_reason": state.get("clarify_reason", ""),
        "evidence": state.get("evidence", []),
    })
    reply = out["reply"]
    # 规则算好的比较结论前置：LLM 的数值转述不会改变这个确定性结论。
    if state.get("compare_conclusion") and state.get("sufficient"):
        reply = state["compare_conclusion"] + "\n" + reply
    # P1 复合题：补查后仍有事项无证据，明示"待确认"——只说缺什么，不补造内容。
    missing = state.get("missing_aspects") or []
    if missing and not out.get("clarify_reason") and "需要澄清" not in reply:
        reply += "；" + "、".join(missing) + " 待确认（现有生效证据未覆盖）。"
    # 成文覆盖（coverage_* 模式）：已知依据在正文漏写时，从证据原句补齐，
    # 不再派 Worker 去找已取到的材料。不声称能证明任意中文改写都正确。
    if rollout.coverage_enabled() and state.get("answer_items"):
        from app.agent.harness.coverage import answer_coverage, apply_answer_patches
        cov = answer_coverage(state.get("answer_items") or [], reply, state.get("evidence", []))
        state["draft_coverage"] = cov
        if cov["patched"]:
            reply = apply_answer_patches(reply, cov)
            with span("control.answer_coverage", action="patch_answer",
                      patched=len(cov["patches"]), miss_stage="answer",
                      refs=[p["ref"] for p in cov["patches"]]):
                pass
    state["reply"] = reply
    if out.get("clarify_reason"):
        state["sufficient"] = False
        state["clarify_reason"] = out["clarify_reason"]
    state["validated_refs"] = out.get("validated_refs", [])
    state["backend"] = out["backend"]
    return state




# ---------------------------------------------------------------- 控制流主体


async def run_harness(
    run_id: str,
    question: str,
    *,
    user_id: str = "",
    as_of_date: str = "",
    session_id: str = "",
    scope_project: str = "",
    space_id: str = "",
    space_ids: list[str] | None = None,
    scope_projects: list[str] | None = None,
    feedback_note: str = "",
    regression_label: str = "",
) -> HarnessState:
    """跑完一遍手写控制流，返回完整 state（含工具留痕，评测表直接可用）。"""
    from app.agent.harness.tools.identity import bind_identity

    # 宿主认证上下文：来源工具只认这里的身份/空间，不信任计划里自报的字段。
    # 用 with 包住整条控制流，任何 return / 异常都会自动解绑。
    with bind_identity(user_id, space_id):
        return await _run_harness_bound(
            run_id, question, user_id=user_id, as_of_date=as_of_date,
            session_id=session_id, scope_project=scope_project, space_id=space_id,
            space_ids=space_ids, scope_projects=scope_projects,
            feedback_note=feedback_note, regression_label=regression_label,
        )


async def _run_harness_bound(
    run_id: str,
    question: str,
    *,
    user_id: str = "",
    as_of_date: str = "",
    session_id: str = "",
    scope_project: str = "",
    space_id: str = "",
    space_ids: list[str] | None = None,
    scope_projects: list[str] | None = None,
    feedback_note: str = "",
    regression_label: str = "",
) -> HarnessState:
    """已绑定认证上下文的控制流主体；不要绕开 run_harness 直接调用。"""
    # 原话单独留档：expand_topic/规划会还原问题，但纯代词追问的会话继承
    # 必须按用户实际输入的短句判断，不能被还原后的完整问题覆盖。
    inbound_question = question
    state: HarnessState = {
        "run_id": run_id, "question": question, "user_id": user_id,
        "as_of_date": as_of_date or "", "rounds": 0, "replanned": False,
        "space_ids": list(space_ids or ([space_id] if space_id else [])),
        "scope_projects": list(scope_projects or ([scope_project] if scope_project else [])),
    }
    if feedback_note:
        state["feedback_note"] = feedback_note
    if regression_label:
        state["regression_label"] = regression_label
    try:
        # ① triage + 显式路由
        triage_step(state)
        if scope_project:
            state.update(asked_project=scope_project, space_id=space_id)

        # ①' 意图层（v2，借鉴 LlamaIndex RouterQueryEngine 选择器 + RAGFlow 多轮分层）：
        #     问题类型 + 追问指代消解 + LLM 项目兜底。正交于 scenario 闸——
        #     intent 决定计划面形态，project 解析决定检索范围，互不覆盖。
        from app.agent.harness import intent
        from app.agent.workflow.triage import _known_projects_mysql
        from app.service import session_store

        state["intent"] = intent.detect_intent(state["question"])
        registry = intent.build_alias_registry([(alias, pid) for pid, alias in _known_projects_mysql()])
        if scope_project:
            from app.service.space_service import list_spaces_for_user
            readable = {s.get("project_id") for s in list_spaces_for_user(user_id)}
            foreign = [(a, p) for a, p in registry if p != scope_project and (
                (len(a) > 1 and a in question) or
                (len(a) == 1 and re.search(re.escape(a) + r"(?=的(?:项目|预算|限额|规则|资料|信息|情况)|项目|空间|和|与|、|呢|$)", question)))]
            # 只拦"读了会越权"的外项目：身份本身可读的空间（如双项目成员做比较）
            # 不拦，改由 compare skill 分别取两侧事实。权限边界仍在工具内部。
            blocked = [(a, p) for a, p in foreign if p not in readable]
            if blocked:
                # 拒绝要带缺项：点名被拦的项目和所问主题，让"部分答复"可解释。
                # 不泄露外项目任何数值——只说"没有可读的X数据"。
                b_names = "、".join(dict.fromkeys(
                    a if len(a) > 1 else (a + "项目") for a, _ in blocked))
                m = re.search(r"([^\s，。？]{1,8})(?:押金|预算|结算周期|规则)", question)
                topic = (m.group(0) if m else "相关")
                reason = (f"当前身份无权读取{b_names}的数据，{b_names}没有可读的{topic}资料，"
                          f"无法比较。仅能回答所选空间内的部分；请切换空间或申请授权后再查。")
                state.update(reply=reason, clarify_reason=reason, sufficient=False,
                             backend="clarify:space-scope", evidence=[], tool_results=[])
                return state
        # 同名会话只在同一身份、同一多选范围内共享；单空间保持旧键。
        scope_ids = state.get("space_ids") or ([space_id] if space_id else [])
        scope_tuple = tuple(sorted({s for s in scope_ids if s}))
        session_id = session_store.scope_key("qa", user_id, scope_ids, session_id) if session_id else ""
        session_ctx = session_store.context(session_id) if session_id else None
        # G2 插话不吞待办：先只读窥视，按回复意图决定是否真正消费。
        pending = session_store.peek_prompt(session_id) if session_id else None
        p_intent = prompt_intent(question, pending) if pending and session_store.prompt_scope(pending) == scope_tuple else "keep"
        if p_intent in ("resume", "cancel"):
            pending = session_store.exchange_prompt(session_id)  # 原子消费
        else:
            pending = None   # 插话/换题：待办留在会话里，本轮不续办
        resumed_choice = None
        if p_intent == "cancel" and session_id:
            session_store.apply_turn(session_id, turn_type="topic_switch", focus_refs=[])
        if pending and session_store.prompt_scope(pending) == scope_tuple:
            choice=question.strip().rstrip('。！？?').removesuffix('的')
            ordinal={'第一个':0,'第二个':1,'第三个':2,'第四个':3,'第五个':4}
            if choice in ordinal and ordinal[choice]<len(pending['options']):
                choice=pending['options'][ordinal[choice]]
            if choice in pending['options']:
                with span("control.resume", action="resume_selection", skill="clarify_confirm",
                          previous_run_id=pending.get("run_id", ""), selection_kind=pending.get("kind", "subject")):
                    pass
                # 只继承问题和所选对象，永远不继承旧数值与证据。
                if pending.get('kind')=='scope':
                    question=choice+'范围：'+pending['question']
                    state['expected_scope']=pending['topic']
                elif str(choice).startswith('SRC-'):
                    # 选中的是来源（同日多场会议之一）：重构成来源追溯问题，
                    # 让 source_trace 按 source_id 精确定位该来源的切片。
                    question=pending['question']+'（选：'+choice+'）'
                    state['selected_source_id']=choice
                    resumed_choice=choice
                else:
                    question=pending['question'].replace('预算',choice+'预算',1)
                    resumed_choice=choice
                state.update(question=question,intent=intent.detect_intent(question))

        # 只承接会议来源定位符，证据仍由 source_read 按本轮权限和发布版本读取。
        if not pending and session_ctx and session_ctx.get("meeting_focus") and re.fullmatch(
                r"(?:那|那么|所以|这次会|那次会|这场会|会上)?(?:到底|具体)?(?:谁(?:来)?负责(?:跟进)?|由谁跟进|负责人是谁|有什么决定|决定了什么|后续怎么安排)[呢吗啊？?。]*",
                question.strip()):
            state["selected_source_id"] = session_ctx["meeting_focus"]

        # 业务日期继承：本轮没给就沿用上一轮的（"那乙呢"和上轮是同一天的事）
        if session_ctx and state["intent"] == intent.INTENT_FOLLOW_UP and not state["as_of_date"]:
            state["as_of_date"] = session_ctx.get("last_as_of_date") or ""
        if not state["as_of_date"]:
            from datetime import date
            state["as_of_date"]=date.today().isoformat()

        from datetime import date
        if state["as_of_date"] != date.today().isoformat():
            reason="精简版只查询当前激活知识，不再支持历史或未来生效日期。"
            state.update(sufficient=False,clarify_reason=reason,reply="需要澄清："+reason,
                         backend="clarify:current-only",evidence=[],filtered_out=[],tool_results=[])
            return state

        # 追问指代消解：显式别名（"那乙项目呢"）精确匹配不需要会话；
        # 纯指代（"它呢"）才继承会话最近项目
        if not scope_project and state["intent"] == intent.INTENT_FOLLOW_UP:
            proj, inherited = intent.resolve_follow_up(state["question"], registry, session_ctx)
            if proj:
                state["asked_project"] = proj
                if inherited:
                    state["session_inherited"] = True

        # LLM 项目兜底：只对追问形态的 unknown 生效（选择器模式）。
        # 普通问题的 unknown 维持"澄清+给选项"（不猜），这是有意保守：
        # 追问是口语省略（"那Q呢"），猜一次价值高；完整问题猜错会放大成答错。
        if state["asked_project"] == "unknown" and state["intent"] == intent.INTENT_FOLLOW_UP:
            proj = await intent.llm_project_fallback(state["question"], registry)
            if proj and proj != "unknown":
                state["asked_project"] = proj
                state["project_via_llm"] = True

        # ② plan → execute → verify，至多 MAX_ROUNDS 轮（首轮 + 一次换面 replan）
        if not scope_project and session_ctx and state["intent"] == intent.INTENT_FOLLOW_UP:
            question = intent.expand_topic(question, registry, session_ctx, state["asked_project"])
            state["question"] = question
            from app.agent.workflow.triage import detect_scenario
            state["scenario"] = detect_scenario(question)

        # ②'' 在线多轮轮次规划：身份/空间校验后、裸句路由前接入。
        #     只有"有会话上下文"的自然语言轮次才规划；点击续办已由 pending
        #     分支直接续原任务，不再多花一次模型调用。
        plan = None
        # 没有检查点的会话不做轮次规划：此时没有可继承的原任务/对象，
        # 规划会把纯代词当成 new 并改写问题，破坏既有会话继承链。
        has_checkpoint = bool(session_store.get_checkpoint(session_id)) if session_id else False
        if session_id and session_ctx and not pending and has_checkpoint:
            plan = await _plan_turn(
                state, question=question, session_id=session_id, run_id=run_id,
                effective_ids=scope_ids, scope_projects=scope_projects,
                session_ctx=session_ctx, registry=registry)
            # 还原问题用于路由与检索；原话留在 raw_question 供显示。
            # 规划已给出有效目标时不让后续裸句 expand 覆盖。
            if plan.resolved_question:
                # 纯代词追问（"它呢？"）依赖原短句走会话继承链；
                # 规划若只是把原任务与原问拼接，保留原短句，避免破坏继承。
                original = (state.get("turn_context") or {}).get("original_task", "")
                raw_q = inbound_question.strip()
                pure_pronoun = (plan.turn_type == "follow_up" and not plan.focus_refs
                                and raw_q in ("它呢", "它呢？", "它呢?", "那个呢", "这个呢")
                                and plan.resolved_question.startswith(original))
                if not pure_pronoun:
                    question = plan.resolved_question
                    state["question"] = question
                # 只在新任务/补槽/纠正/换题时重判 intent。
                # follow_up 的纯代词（"它呢"）要靠原句的会话继承链，
                # 还原成完整问题后重判会把它误判成 rule_query。
                if plan.turn_type in ("new", "slot_fill", "correction", "topic_switch"):
                    state["intent"] = intent.detect_intent(question)
                    from app.agent.workflow.triage import detect_scenario
                    state["scenario"] = detect_scenario(question)
            # 目标项目收窄：只认已勾选且在可见范围内的项目。
            if plan.target_projects and set(plan.target_projects) <= set(scope_projects):
                state["asked_project"] = (plan.target_projects[0]
                                          if len(plan.target_projects) == 1
                                          else state.get("asked_project", "unknown"))
            # 事实归属追问：锁定上轮证据对应项目/空间，禁止同金额替代品。
            if plan.focus_intent == "ownership" and plan.focus_refs:
                state["ownership_refs"] = list(plan.focus_refs)
                state["ownership_project"] = (plan.target_projects[0]
                                              if plan.target_projects else "")

        # ②' 技能路由（可插拔）：每轮按执行方法选 skill，默认事实问答走动。
        #     skill 只给方法， execute/verify 仍由主控统一调度、闸门统一裁决。
        from app.agent.harness.skills import router
        skill_id = router.detect_skill(question)
        # 规划技能优先：补槽句"按已批预算比"裸句会被判成 fact_answer，
        # 但它是上一轮 compare 的续办，必须用规划给的 compare。
        # 规划只在技能属于目录且目标空间合法时才覆盖，绝不放大范围。
        if plan and plan.skill_id in ("fact_answer", "compare", "source_trace") \
                and set(plan.target_space_ids) <= set(scope_ids or []):
            skill_id = plan.skill_id
            state["skill_from_plan"] = True
        # 追问续办若继承了来源选项，强制走来源追溯（"第二个"本身不含会议词）。
        if state.get("selected_source_id"):
            skill_id = router.SKILL_SOURCE
        state["skill"] = skill_id
        state["skill_rule_would_be"] = router.detect_skill(question)
        from app.agent.harness.skills import catalog
        with span("control.select_skill", action="select_skill",
                  skill_id=skill_id, skill_version=catalog.skill_version(skill_id),
                  switch_reason="followup_source" if state.get("selected_source_id") else "rule_match"):
            mark(skill_id=skill_id, skill_version=catalog.skill_version(skill_id))

        if skill_id == router.SKILL_SOURCE:
            # 来源追溯：定位来源 → 读授权切片 → 摘录。执行结果交给 verify 回放。
            from app.agent.harness.tools import registry as reg
            space = space_id or ""
            if not space:
                from app.service.space_service import resolve_space
                _, pid = resolve_space(project_id=state["asked_project"])
                space = __import__("app.service.space_service", fromlist=["project_space"]).project_space(pid)
            raw = router.source_plan(question, user_id, space)
            # 三态：baseline 保持旧的跨页 Reader；coverage_* 走缺口补证。
            # 首读页大小三组一致（first_read_pages），不再随补证开关变化——
            # 否则 A/B/C 首读内容不同，无法区分补证收益与首读变短的收益。
            # 配对实验下（含 baseline 同首读）统一关掉旧 Reader，A 组保持纯 baseline，
            # C 组的补证走 supplement_enabled，不依赖 want_reader。
            want_reader = (rollout.reader_enabled() and router.needs_reader(question)
                           and not rollout.paired_first_pages())
            first_pages = (rollout.first_read_pages() if rollout.paired_first_pages()
                           else (1 if want_reader else 20))
            if state.get("selected_source_id"):
                # 已选定来源：直接按 source_id 读切片，不再列选项。
                raw = [{"tool": "source_read", "arguments": {
                    "viewer_id": user_id, "space_id": space,
                    "source_id": state["selected_source_id"], "block_ids": [],
                    "page_size": first_pages}}]
            state["plan"] = [s for s in raw if reg.get(s["tool"]) is not None]
            state["_source_mode"] = True
            state["_reader_enabled"] = bool(want_reader)
            state["completion_mode"] = rollout.evidence_completion_mode()
        elif skill_id == router.SKILL_COMPARE:
            # 比较：按用户勾选的空间/项目分组检索，每组各取 top_k，
            # 避免甲侧高分把全局 top_k 占满导致乙侧无候选。
            state["plan"] = router.compare_plan(
                question, state["asked_project"], user_id, state["as_of_date"],
                space_ids=state.get("space_ids") or [],
                projects=state.get("scope_projects") or [])
            state["_compare_mode"] = True
        else:
            state["plan"] = rule_plan(question, state["asked_project"],
                                      state["scenario"], user_id, state["as_of_date"], state["intent"])
            # 目标空间锁定：规划给的目标必须真正传到检索工具。
            # 已选空间之外的项目由 resolve_scope 挡在入口，这里再做一次收窄，
            # 保证"那乙项目当前有多少"只查乙，不回退甲或通用资料。
            if plan and plan.target_projects and len(plan.target_projects) == 1:
                locked = plan.target_projects[0]
                if locked in (scope_projects or []):
                    for step in state["plan"]:
                        if step.get("tool") in ("knowledge_search", "wiki_search") \
                                and "arguments" in step:
                            step["arguments"]["project"] = locked
                            step["arguments"]["cross_project"] = False
        verdict = {}
        for round_no in range(1, MAX_ROUNDS + 1):
            if state["intent"] == intent.INTENT_SOURCE:
                from app.agent.harness.skills import source_impact
                if state["plan"]:
                    with span("control.execute", action="execute", round=round_no):
                        await execute_step(state)
                source_impact.finish(state)
                break
            with span("control.execute", action="execute", round=round_no):
                await execute_step(state)
            if state.get("_source_mode") and state.get("_reader_enabled") and any(
                    r.get("name") == "source_read" and r.get("ok")
                    for r in state.get("tool_results", [])):
                with span("reader.delegate", action="delegate", source_mode=True,
                          question_hint="cross_reference"):
                    await _reader_loop(state, question, user_id, space_id)
            if round_no==1 and session_id and space_id:
                if resumed_choice and not state.get("_source_mode") and not any(
                        resumed_choice in (r.get('data') or {}).get('matched_budget_subjects',[])
                        for r in state['tool_results'] if r.get('ok')):
                    reason='不能在当前可见版本中核实刚才选择的预算对象，请重新选择或稍后重试。'
                    state.update(reply=reason,clarify_reason=reason,sufficient=False,evidence=[],
                                 verdict='selection_unavailable',backend='clarify:refresh-selection')
                    return state
                options=next(((r.get('data') or {}).get('clarification_options') for r in state['tool_results']
                              if r.get('ok') and (r.get('data') or {}).get('clarification_options')),None)
                if options:
                    with span("control.clarify", action="request_selection", skill="clarify_confirm",
                              origin_skill=state.get("skill", ""), option_count=len(options)):
                        session_store.exchange_prompt(session_id,dict(question=question,options=options,
                            space=space_id,spaces=list(scope_ids),run_id=run_id))
                    reason='你问的是哪一类预算？'+ '、'.join(o+'预算' for o in options)+'。'
                    state.update(reply=reason,clarify_reason=reason,sufficient=False,evidence=[],
                                 verdict='awaiting_selection',backend='clarify:subject')
                    return state
            with span("control.verify", action="verify", round=round_no):
                verdict = verify_step(state)
                mark(verdict=verdict.get("verdict", ""),
                     stop_reason=verdict.get("clarify_reason", ""))
            if verdict.get('scope_options'):
                if session_id and space_id:
                    if state.get("_source_mode"):
                        # 同日多场：存来源选项，续办时按 source_id 精确读取。
                        session_store.exchange_prompt(session_id,dict(kind='source',question=question,run_id=run_id,
                                                      options=verdict['scope_options'],space=space_id,
                                                      spaces=list(scope_ids)))
                    else:
                        session_store.exchange_prompt(session_id,dict(kind='scope',topic=verdict.get('topic',''),question=question,run_id=run_id,
                                                      options=verdict['scope_options'],space=space_id,
                                                      spaces=list(scope_ids)))
                    with span("control.clarify", action="request_selection", skill="clarify_confirm",
                              origin_skill=state.get("skill", ""), option_count=len(verdict["scope_options"])):
                        pass
                break
            if verdict.get("sufficient") and not state.get("missing_aspects"):
                break
            # replan 条件改为读裁决给的结构化字段 retryable——
            # 它与旧的 `not state["evidence"]` 严格同义（证据为空才重查），
            # 但"为什么重查/为什么不重查"现在是数据，不再藏在魔法 if 里。
            # 内容级闸（冲突/pending/推断）保留证据 → retryable=False，不 replan：
            # 换面解决的是"没找到"，不是"找到了不能用"。
            replanable = bool(verdict.get("retryable"))
            # P1 复合题：证据非空但有事项未被覆盖，允许换检索面补查一次。
            # 冲突/待确认类内容闸仍不补查——那是"找到了不能用"，换面无益。
            missing = state.get("missing_aspects") or []
            content_gate = verdict.get("verdict") in ("conflict", "pending", "lesson_only")
            if missing and verdict.get("sufficient") and not content_gate:
                replanable = True
            if round_no < MAX_ROUNDS and replanable and state["tool_results"]:
                if state.get("_source_mode"):
                    # 来源追溯的 replan 只能往"读切片"走，不能切回关键词检索：
                    # lookup 已精确定位到唯一来源时，下一步是 source_read 取原文。
                    unique = next(
                        (r for r in state["tool_results"] if r.get("ok")
                         and r.get("name") == "source_lookup"
                         and (r.get("data") or {}).get("status") == "unique"
                         and (r.get("data") or {}).get("candidates")),
                        None,
                    )
                    if unique:
                        sid = unique["data"]["candidates"][0]["source_id"]
                        space = space_id or ""
                        if not space:
                            from app.service.space_service import resolve_space
                            space, _ = resolve_space(project_id=state["asked_project"])
                        replan_pages = (rollout.first_read_pages()
                                        if rollout.paired_first_pages()
                                        else (1 if state.get("_reader_enabled") else 20))
                        state["plan"] = [{"tool": "source_read", "arguments": {
                            "viewer_id": user_id, "space_id": space, "source_id": sid,
                            "block_ids": [], "page_size": replan_pages}}]
                        state["replanned"] = True
                    else:
                        break
                else:
                    first = next(
                        (r for r in state["tool_results"]
                         if _retrieval_result(r)),
                        None,
                    )
                    first_backend = (first.get("data") or {}).get("backend", settings.retrieval.backend) if first else settings.retrieval.backend
                    state["plan"] = replan_plan("、".join(missing) if missing else question, state["asked_project"], user_id,
                                                state["as_of_date"], first_backend)
                    state["replanned"] = True
            else:
                break

        # ②' 项目闸：普通问题未识别项目时，即使检索到证据也不猜项目——
        #     多项目数据下，模糊问题的证据可能来自任意空间，直接回答等于绕过项目隔离。
        #     追问（session_inherited）已解析出项目，不受此闸影响。
        if (state.get("asked_project") == "unknown"
                and state["intent"] != intent.INTENT_FOLLOW_UP):
            state.update(sufficient=False,
                         clarify_reason="问题未指明项目，请明确要查询哪个项目。",
                         reply="", evidence=[], backend="clarify:unknown-project")

        # ②'' 证据补全：coverage_* 模式在初检后构造待答项，真实缺口才补证。
        #      baseline 完全跳过，响应契约不变。
        if rollout.coverage_enabled() and state["intent"] != intent.INTENT_SOURCE:
            from app.agent.harness.coverage import (build_answer_items, STATUS_NOT_RETRIEVED,
                                                    supplement_outcome_text)
            state["answer_items"] = build_answer_items(
                question, state.get("evidence", []),
                conflict=state.get("verdict") == "conflict",
                needs_choice=any(state.get("scope_options") or []) or
                             state.get("verdict") == "awaiting_selection")
            # G4：综述问法强制逐项核验议题/决定/后续行动（缺项只针对现有证据）。
            from app.agent.harness import synthesis
            state["answer_mode"] = synthesis.detect_answer_mode(question)
            if state["answer_mode"] == "summary":
                plan = synthesis.summary_plan(question, state.get("evidence", []))
                state["answer_items"] = plan["items"]
            gaps = [i for i in state["answer_items"] if i["status"] == STATUS_NOT_RETRIEVED]
            if state.get("completion_mode") == "baseline":
                state["completion_mode"] = rollout.evidence_completion_mode()
            trigger = ("real_gap_with_cursor" if gaps else "no_gap")
            state["supplement_trigger"] = trigger
            if (rollout.supplement_enabled() and gaps
                    and state.get("_source_mode")
                    and not state.get("scope_options")
                    and state.get("verdict") != "conflict"):
                # 真实缺口：有未查页/相邻段才委派；无线索直接记"材料未载"，
                # 不因为模式开着就机械起 Worker。
                reads = [r for r in state.get("tool_results", [])
                         if r.get("name") == "source_read" and r.get("ok")]
                has_cursor = bool(reads and (reads[-1].get("data") or {}).get("has_more"))
                if has_cursor:
                    with span("supplement.delegate", action="delegate",
                              trigger=trigger, gap_count=len(gaps),
                              gaps=[g["id"] for g in gaps]):
                        await _supplement_loop(state, question, user_id, space_id,
                                               state["answer_items"])
                else:
                    state["supplement"] = dict(
                        delegated=False, stop_reason="no_unread_cue",
                        notes=[supplement_outcome_text("not_in_materials", g["aspect"])
                               for g in gaps])
            else:
                state.setdefault("supplement", dict(delegated=False, stop_reason=trigger))
        else:
            state.setdefault("completion_mode", rollout.evidence_completion_mode())

        # ③ 成文 + 收尾标记（与旧管线同一套 answer/feedback/regress 语义）
        # 老的 source_impact 技能在循环内自己 finish 成文，这里跳过；
        # 新路由选出的 skill（含 source_trace/compare）只给方法，仍走统一成文。
        if state["intent"] != intent.INTENT_SOURCE:
            with span("control.answer", action="answer", backend=state.get("backend", "")):
                await answer_step(state)
                mark(backend=state.get("backend", ""),
                     stop_reason=state.get("clarify_reason", "") or state.get("reason", ""))

        # ③' 澄清增强：未识别项目时，把 project_list 的结果变成"可查询的空间"提示——
        #    澄清要推动解决（计划书原话），光说"请明确项目"不给选项是半截澄清。
        #    必须在 answer_step 之后追加，否则 reply 会被成文覆盖。
        #    判 state 而非 verdict：②' 项目闸会把 state.sufficient 强制置 False，
        #    此时 verdict 可能仍为 True（有证据但项目不明），用 verdict 会漏给选项。
        if not state.get("sufficient") and state.get("asked_project") == "unknown":
            spaces = next(
                (r["data"].get("spaces") for r in state.get("tool_results", [])
                 if r.get("ok") and r.get("name") == "project_list"
                 and isinstance(r.get("data"), dict)),
                None,
            )
            if spaces:
                names = "、".join(str(s.get("name") or s.get("space_id")) for s in spaces)
                state["reply"] = f'{state.get("reply", "")}\n当前可查询的空间：{names}。'

        from app.agent.workflow.feedback import feedback_node
        from app.agent.workflow.regress import regress_node
        feedback_node(state)
        regress_node(state)

        # ⑤ 记入会话（内存压缩：最近 FULL_KEEP 轮完整，更早折成摘要）
        session_store.record(
            session_id,
            question=question,
            asked_project=state.get("asked_project", "unknown"),
            evidence_ids=[i["id"] for i in state.get("evidence", [])],
            as_of_date=state.get("as_of_date", ""),
            meeting_focus=(state.get("selected_source_id", "") if state.get("sufficient")
                           and state.get("_source_mode") and state.get("evidence") else ""),
        )
        return state
    except MysqlUnavailable:
        raise
    except Exception as exc:
        logger.exception("harness 控制流异常 run=%s", run_id)
        from app.capability.llm import rule_answer
        state["reply"] = rule_answer(question, [], [])
        state["backend"] = f"fallback(workflow-error: {type(exc).__name__})"
        state.setdefault("evidence", [])
        state.setdefault("filtered_out", [])
        state["sufficient"] = False
        return state


def resolve_scope(user_id: str, space_ids: list[str]) -> dict:
    """多选空间 → {space_ids, projects}；逐个核对成员权限，无权限抛 403。

    独立于 ask 的纯函数，便于单测与 server 复用；resolve_space 是唯一
    space_id→project_id 的权威映射，不在此处自行拼接。
    """
    from app.service.space_service import resolve_space, list_spaces_for_user
    from app.service.member_service import ApiError
    # 同一集合换序等价：去空、去重、排序；权限核对用原集合，输出用规范集合。
    ids = sorted({s.strip() for s in space_ids if str(s).strip()})
    readable = {s['space_id'] for s in list_spaces_for_user(user_id)}
    denied = [s for s in ids if s not in readable]
    if denied:
        raise ApiError(403, "无权查询所选空间：" + "、".join(denied))
    projects = []
    for sid in ids:
        _, pid = resolve_space(space_id=sid)
        if pid and pid != "general" and pid not in projects:
            projects.append(pid)
    return {"space_ids": ids, "projects": sorted(projects)}


async def ask(
    question: str,
    *,
    user_id: str = "",
    as_of_date: str = "",
    session_id: str = "",
    run_id: str = "local",
    space_id: str = "",
    space_ids: list[str] | None = None,
    resume: dict | None = None,
) -> dict:
    """控制流对外入口；有空间时固定查询范围，离线样例保持兼容。

    旧样例通道（无身份或 MySQL 未配置）直接委托旧 pipeline——
    JSON 固定样例与离线评测的行为保持原样，harness 只服务治理主链。
    """
    # G3 统一续办：resume={interaction_id, choice_id} 转成对原任务的文本回答，
    # 与自由文本走同一条会话续办链路（点击不增加规划模型调用）。
    from app.agent.harness import interaction as _ix
    if resume and resume.get("choice_id"):
        question = str(resume["choice_id"])
    # 多选范围：space_ids 优先，缺省回落到单 space_id（旧前端/旧测试兼容）。
    effective_ids = [s.strip() for s in (space_ids or []) if str(s).strip()]
    if not effective_ids and space_id:
        effective_ids = [space_id]
    scope = resolve_scope(user_id, effective_ids) if effective_ids else {"space_ids": [], "projects": []}
    effective_ids = scope["space_ids"]
    scope_projects = scope["projects"]
    scope_project = scope_projects[0] if scope_projects else ""
    space_id = effective_ids[0] if effective_ids else ""
    if not (settings.mysql.configured and user_id):
        from app.agent.workflow.pipeline import ask as pipeline_ask
        return await pipeline_ask(question, user_id=user_id,
                                  as_of_date=as_of_date, run_id=run_id)

    if rollout.old_path_only():
        from app.agent.workflow.pipeline import ask as pipeline_ask
        old = await pipeline_ask(question, user_id=user_id,
                                 as_of_date=as_of_date, run_id=run_id)
        # 整链回退也必须保留最新撤回屏障：旧路径的答案不得携带已撤回片段。
        try:
            from app.service.knowledge_db import load_retrievable_items
            allowed = {r["id"] for r in load_retrievable_items(user_id)}
            ids = list(old.get("evidence_ids") or [])
            if ids and not set(ids) <= allowed:
                old.update(evidence_ids=[], evidence=[],
                           reply="依据已撤回或权限发生变化，请重新提问。")
        except Exception:
            old.update(evidence_ids=[], evidence=[], reply="撤回屏障不可用，暂不返回依据。")
        return old

    if any(sid and not rollout.allows_space(sid) for sid in effective_ids):
        raise ApiError(403, "当前灰度范围未覆盖所选空间")

    from app.service.compiled_wiki import query_snapshot
    from app.service import session_store
    confirmation_key = (session_store.scope_key('confirm', user_id, effective_ids, session_id)
                        if effective_ids else None)
    previous=session_store.exchange_prompt(confirmation_key)
    if question.strip().rstrip('。！') in ('请负责人确认','提交负责人确认','请负责人核对','提交核对请求'):
        reply='没有可提交的本空间冲突，请先重新查询需要核对的规则。'
        event=None
        if rollout.is_shadow():
            previous=None   # 影子不消费正式确认任务，也不产生回执
        from hashlib import sha256
        with span("side_effect.confirm", action="confirm",
                  idempotency_key=sha256(str(confirmation_key or "").encode()).hexdigest()[:12],
                  pending_present=bool(previous), previous_run_id=(previous or {}).get("run_id", "")) as cspan:
            if previous and session_store.prompt_scope(previous) == tuple(effective_ids):
                from app.service.compiled_wiki import published
                from app.service.feedback_store import submit
                # 提交时实时重验身份：待办建立后可能已被撤权（G1）。
                from app.service.space_service import list_spaces_for_user
                readable_ids = {s.get("space_id") for s in list_spaces_for_user(user_id)}
                # G1 逐空间复核：待办按每个相关空间保存发布号与分组证据 ID，
                # 提交时逐空间重验身份、版本与当前引用；任一侧撤回/换版/撤权
                # 都不写反馈、不出回执。旧单空间待办（release/ids/space）仍按原契约。
                wanted = tuple(effective_ids)
                is_multi = "by_space" in previous  # 新多空间待办才有分组字段
                if is_multi:
                    releases = previous.get("releases") or {}
                    by_space = previous.get("by_space") or {}
                else:
                    # 旧单空间待办沿用原契约：单数字段，ids 可为空（审计/历史用例）。
                    releases = ({previous["space"]: previous["release"]}
                                if previous.get("space") else {})
                    by_space = ({previous["space"]: list(previous.get("ids") or [])}
                                if previous.get("space") else {})
                checked = []
                valid = bool(wanted)
                for sid in wanted:
                    # 身份：当前用户仍可读该空间（撤权即挡，且不泄露其数据）。
                    if sid not in readable_ids:
                        valid = False
                        break
                    current = published(user_id, sid) or {}
                    if releases.get(sid) != current.get("draft_id"):
                        valid = False
                        break
                    group_ids = by_space.get(sid)
                    if is_multi:
                        # 多空间：发布号存在却没有该空间的分组证据 ID → 未逐空间核对（G1）。
                        if not group_ids or not set(group_ids) <= set(current.get("records", {}).keys()):
                            valid = False
                            break
                    else:
                        # 单空间旧契约：空 ids 合法，只要不引用已撤记录。
                        if not set(group_ids or []) <= set(current.get("records", {}).keys()):
                            valid = False
                            break
                    checked.append(sid)
                if valid:
                    event=submit(user_id,previous['run_id'],'请求负责人核对原问答中两项现行依据的适用范围与替代关系。')
                    reply='已提交负责人核对，反馈编号：'+event['id']+'。当前规则尚未变更。'
                else:
                    reply='相关依据或发布版本已变化，请重新查询后再提交。'
                cspan.update(checked_spaces=checked)
            cspan.update(result_status='submitted' if event else 'no_receipt',
                         receipt_id=event['id'] if event else '')
        if rollout.is_shadow():
            reply = '影子运行：不提交确认、不产生回执，也不向用户返回结论。'
        confirm_state = dict(
            run_id=run_id, question=question, user_id=user_id, space_id=space_id,
            reply=reply, backend='confirmation', sufficient=False, evidence=[],
            evidence_ids=[], tool_results=[], rounds=0, skill='clarify_confirm',
            confirmation_id=event['id'] if event else None,
            verdict='submitted' if event else 'clarify',
            publication_status=dict(route='confirmation' if event else 'clarify',
                                    evidence_ok=False, verdict='submitted' if event else 'clarify'),
            clarify_reason='' if event else reply)
        from app.service.trace_store import write_trace
        write_trace(run_id, confirm_state)
        return dict(confirm_state, pending_related=[], as_of_date=as_of_date)
    with query_snapshot() as versions:
        state = await run_harness(run_id, question, user_id=user_id, as_of_date=as_of_date,
                                  session_id=session_id, scope_project=scope_project, space_id=space_id,
                                  space_ids=effective_ids, scope_projects=scope_projects)
        if state.get('evidence'):
            from app.service.knowledge_db import load_retrievable_items
            allowed = {r['id'] for r in load_retrievable_items(user_id)}
            if any(r['id'] not in allowed for r in state['evidence']):
                state.update(evidence=[], reply='依据已撤回或权限发生变化，请重新提问。',
                             clarify_reason='依据已失效', verdict='clarify', tool_results=[])
        state['wiki_releases'] = versions.copy()
    # 每轮出口都写检查点：成功、部分作答、澄清都要能续办。
    # 用与 _run_harness_bound 相同的范围键；迟到响应凭版本被丢弃。
    if session_id and effective_ids:
        qa_key = session_store.scope_key("qa", user_id, effective_ids, session_id)
        if not state.get("turn_context"):
            # 首轮/点击续办：规划入口未跑，仍要从本轮 state 建立可续办起点，
            # 否则下一轮补槽看不到原任务与对象。
            from app.agent.harness import planning
            prev_cp = session_store.get_checkpoint(qa_key) or {}
            state["turn_context"] = planning.build_context(
                checkpoint=prev_cp, session_ctx=None, question=question,
                selected_spaces=effective_ids, scope_projects=scope_projects)
            try:
                from app.agent.workflow.triage import _known_projects_mysql
                state["turn_context"]["aliases"] = [
                    [a, p] for a, p in _known_projects_mysql()]
            except Exception:
                pass
            state.setdefault("raw_question", question)
        cp = checkpoint_from_state(state)
        # checkpoint_from_state 的 version 已 = 上轮版本+1；expected_version
        # 是写入前看到的上轮版本，只有它匹配才写（迟到响应不覆盖新焦点）。
        prev_version = int((prev_cp := session_store.get_checkpoint(qa_key) or {}).get("version") or 0)
        write_checkpoint(qa_key, cp, expected_version=prev_version)
    # 待激活相关记录：仅供展示，独立字段返回。绝不并入 evidence/evidence_ids，
    # 也不参与成文——否则 pending 候选会被当成现行依据（评测"候选未发布"题即此错）。
    pending_related = []
    project = state.get("asked_project", "unknown")
    if project not in ("unknown", ""):
        try:
            from app.service.knowledge_db import load_pending_related
            pending_related = load_pending_related(
                user_id, project, state.get("question", question))
        except Exception:
            logger.warning("待激活记录读取失败 run=%s", run_id, exc_info=True)
    refs=state.get('validated_refs') or []
    current={r['id'] for r in state.get('evidence',[]) if r.get('status','active')=='active' and r.get('active',True)}
    valid=bool(refs) and set(refs)<=current
    verdict=state.get('verdict') or 'unknown'
    if state.get('backend','').endswith('(guard:refs)') and (not valid or verdict!='pass' or not state.get('sufficient')):
        state.update(reply='本轮依据或裁决已变化，请重新查询。',clarify_reason='发布条件未满足',sufficient=False)
    if verdict=='conflict':
        route='conflict'
    elif not state.get('sufficient') or state.get('clarify_reason'):
        route='clarify'
    elif state.get('missing_aspects'):
        route='partial'
    elif valid and verdict=='pass':
        route='answer'
    else:
        route='evidence' if current else 'clarify'
    state['publication_status']=dict(route=route,evidence_ok=valid,verdict=verdict)
    if rollout.is_shadow():
        state.update(reply='影子运行：不消耗正式待办、不写反馈或确认、不向用户返回结论。',
                     evidence=[], evidence_ids=[], verdict='shadow',
                     publication_status=dict(route='shadow', evidence_ok=False, verdict='shadow'))
        set_root(publication_route='shadow', mode='shadow')
    else:
        set_root(publication_route=route, release_revisions=versions,
                 stop_reason=state.get('clarify_reason', '') or state.get('reason', ''))
    # 证据补全 Trace（方案第 3 节）：首读/补证/成文三阶段的证据定位符与触发原因、
    # 委派步数、停止原因、漏项阶段，按请求挂同一根。只记 ID 与枚举，不记正文/用户原话。
    if rollout.paired_first_pages():
        reads = [r for r in state.get('tool_results', [])
                 if r.get('name') == 'source_read' and r.get('ok')]
        first_locators = [p.get('block_id', '') for r in reads[:1]
                          for p in ((r.get('data') or {}).get('passages') or [])]
        sup = state.get('supplement') or {}
        cov = state.get('draft_coverage') or {}
        added = list(sup.get('added_refs') or [])
        with span('control.completion_trace', action='coverage_trace',
                  completion_mode=state.get('completion_mode', ''),
                  answer_item_count=len(state.get('answer_items') or []),
                  answer_item_statuses=[i.get('status', '')
                                        for i in state.get('answer_items') or []],
                  supplement_trigger=state.get('supplement_trigger', ''),
                  supplement_delegated=bool(sup.get('delegated')),
                  supplement_steps=sup.get('steps', 0),
                  supplement_stop_reason=sup.get('stop_reason', ''),
                  miss_stage=cov.get('miss_stage', ''),
                  draft_patched=bool(cov.get('patched')),
                  first_read_locators=first_locators,
                  supplement_locators=added,
                  draft_locators=[p.get('ref', '') for p in (cov.get('patches') or [])]):
            mark(completion_locator_count=len(set(first_locators + added)))
    # 可回放轨迹：运行结束时写一次快照；落盘失败不影响回答。
    from app.service.trace_store import write_trace
    trace_path = write_trace(run_id, state)
    if trace_path and state.get('verdict')=='conflict' and state.get('evidence'):
        # G1：待办按每个相关空间保存发布号与分组证据 ID；提交时逐空间复核。
        # 只把 truly 参与本轮、且有有效发布号的空间写入待办；无发布号的空间不伪装成已核对。
        by_space: dict[str, list[str]] = {}
        for r in state['evidence']:
            sid = r.get('space_id') or space_id
            if sid:
                by_space.setdefault(sid, []).append(r['id'])
        releases = {sid: versions[sid] for sid in by_space if sid in versions}
        # 仍保留旧单数字段供历史前端/测试读取；判定时以 releases/by_space 为准。
        if releases:
            session_store.exchange_prompt(confirmation_key, dict(
                space=space_id, spaces=list(effective_ids),
                release=versions.get(space_id, next(iter(releases.values()))),
                ids=[r['id'] for r in state['evidence']],
                releases=releases, by_space=by_space, run_id=run_id))
    return {
        "question": question,
        "space_id": space_id,
        "space_ids": state.get("space_ids", []),
        "compare_targets": state.get("compare_targets", []),
        "compare_unselected": state.get("compare_unselected", []),
        "publication_status": state["publication_status"],
        # 在线多轮可定位字段：原话、还原问题、规划来源、请求/选中/目标空间、
        # 选中技能与逐侧证据。供隔离 HTTP 与在用服务按轮断言。
        "raw_question": state.get("raw_question", question),
        "resolved_question": state.get("question",question),
        "skill": state.get("skill", ""),
        "intent": state.get("intent", ""),
        "plan_source": state.get("plan_source", ""),
        "plan_target_space_ids": state.get("plan_target_space_ids", []),
        "plan_target_projects": state.get("plan_target_projects", []),
        "plan_focus_refs": state.get("plan_focus_refs", []),
        "run_id": run_id,
        "clarification_choices": state.get("choices", []) if session_id and route == "clarify" and not rollout.is_shadow() else [],
        # G3 统一交互协议：与 clarification_choices 同源，但带 id/kind/expires_at。
        # 旧前端继续读 clarification_choices；新前端优先读 interaction。
        "interaction": _build_interaction(state, route, session_id, run_id),
        "wiki_releases": state['wiki_releases'],
        "reply": state.get("reply", ""),
        "backend": state.get("backend", backend_label()),
        "asked_project": state.get("asked_project", "unknown"),
        "scenario": state.get("scenario", "normal"),
        "source": state.get("source", "mysql"),
        "retrieval_backend": next(((r.get('data') or {}).get('backend', r['name']) for r in reversed(state.get('tool_results', [])) if _retrieval_result(r)), settings.retrieval.backend),
        "as_of_date": state.get("as_of_date", ""),
        "evidence_ids": [i["id"] for i in state.get("evidence", [])],
        # 证据完整条目：主题/版本/生效期/来源/正文——权限已在检索闸按身份裁过，
        # 进证据的条目必然是当前用户可读的，前端据此做证据卡可视化
        "evidence": state.get("evidence", []),
        # 待激活相关记录：展示用，未激活、不可作为现行依据；不在证据链内。
        "pending_related": pending_related,
        "filtered_out": state.get("filtered_out", []),
        "clarify_reason": state.get("clarify_reason", ""),
        # 结构化裁决留痕：为什么通过/为什么澄清/是否允许重查（评测表直接读）
        "verdict": state.get("verdict", ""),
        "reason": state.get("reason", ""),
        "retryable": state.get("retryable", False),
        "missing_aspects": state.get("missing_aspects", []),
        # 证据补全留痕（方案第 3 节）：三态模式、待答项、补证/成文覆盖。
        # 只回结构化标识与枚举，不回正文，保持原响应契约的兼容性。
        "completion_mode": state.get("completion_mode", "baseline"),
        "answer_items": state.get("answer_items", []),
        "supplement": state.get("supplement", {}),
        "draft_coverage": state.get("draft_coverage", {}),
        # harness 留痕：工具记录/轮数/replan（评测表 / 调试用）
        "tool_results": state.get("tool_results", []),
        "rounds": state.get("rounds", 0),
        "replanned": state.get("replanned", False),
        # 意图层 v2 留痕：问题类型 / 会话继承 / LLM 兜底是否生效
        "intent": state.get("intent", "normal"),
        "skill": state.get("skill", ""),
        "session_inherited": state.get("session_inherited", False),
        "project_via_llm": state.get("project_via_llm", False),
        # 轨迹文件（可回放）；落盘失败时为 None
        "trace_path": trace_path,
    }
