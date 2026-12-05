"""结构化轮次规划（执行文档 G2 / 第三节）。

设计纪律：
- LLM 只做一次"上下文规划"，输出严格 Pydantic 模型；无权提交副作用、
  无权改变权限、无权自行声明证据充分。
- 目标空间只能从当前可见空间里选；技能只能从注册表目录里选；
  缺字段、超时、非法 ID 一律回退确定性路由（fallback），绝不猜首空间。
- 规则路由仍是默认主路径（planner.py 的 rule_plan）；本模块只在需要
  结构化输出时被主控/测试调用，失败有确定性出口。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

TurnType = Literal["new", "follow_up", "correction", "slot_fill", "topic_switch"]


class TurnPlan(BaseModel):
    """一轮规划的结构化输出；strict 校验，不接受额外字段类型 coercion。

    约束（在线多轮修复工单第二节）：可见空间不是已选空间，已选空间也不是
    本轮目标空间。target_projects / target_space_ids 只能来自检查点继承或
    本轮显式点名，并经宿主逐空间复核；模型无权放宽。
    """
    turn_type: TurnType
    target_space_ids: list[str] = Field(default_factory=list)
    resolved_question: str
    focus_refs: list[str] = Field(default_factory=list)
    skill_id: str
    missing_fields: list[str] = Field(default_factory=list)
    plan_source: str = "llm"   # rule / llm+guard / fallback / llm，记录来源便于审计

    # 续办字段：原任务、目标项目与还原问题绑定用的指标/口径。
    original_task: str = ""
    original_skill: str = ""
    target_projects: list[str] = Field(default_factory=list)
    topic: str = ""
    metric: str = ""
    period: str = ""
    caliber: str = ""
    focus_intent: str = ""     # ownership / "" —— 上轮事实归属核实
    candidate_label: str = ""

    @field_validator("resolved_question")
    @classmethod
    def _question_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("resolved_question 不能为空")
        return v.strip()


def build_context(*, checkpoint: dict | None, session_ctx: dict | None,
                  question: str, selected_spaces: list[str] | None = None,
                  scope_projects: list[str] | None = None,
                  pending: dict | None = None, p_intent: str = "keep") -> dict:
    """共享上下文构造器：测试与异步链路读同一份规范化输入。

    只从检查点取"接着查什么"的线索（原任务/对象/指标/口径/事实归属），
    金额与时效仍逐轮从有效发布面核对，不在这里缓存答案。
    """
    cp = checkpoint or {}
    prior = session_ctx or {}
    spaces = [s for s in (selected_spaces or []) if s]
    ctx = dict(
        raw_question=question,
        original_task=cp.get("original_task", ""),
        original_skill=cp.get("original_skill", ""),
        target_projects=list(cp.get("target_projects") or []),
        target_space_ids=list(cp.get("target_space_ids") or spaces),
        topic=cp.get("topic", ""), metric=cp.get("metric", ""),
        period=cp.get("period", ""), caliber=cp.get("caliber", ""),
        answered=list(cp.get("answered") or []),
        missing=list(cp.get("missing") or []),
        step=cp.get("step", ""),
        fact_ownership=[dict(x) for x in (cp.get("fact_ownership") or [])],
        pending_id=cp.get("pending_id", ""),
        candidates=[dict(x) for x in (cp.get("candidates") or [])],
        recent_questions=list(prior.get("recent_questions") or []),
        last_project=prior.get("last_project", ""),
        meeting_focus=prior.get("meeting_focus", ""),
        aliases=[tuple(x) for x in (cp.get("aliases") or [])],
        checkpoint_version=int(cp.get("version") or 0),
        selected_spaces=spaces,
        scope_projects=list(scope_projects or []),
        pending=dict(pending or {}),
        p_intent=p_intent,
    )
    if not ctx["target_space_ids"]:
        ctx["target_space_ids"] = list(spaces)
    return ctx


_PLAN_PROMPT = """你是问答规划器。只输出 JSON，不要多余文字。
从可见空间与技能目录中为当前问题选目标空间与技能。
字段：turn_type(new/follow_up/correction/slot_fill/topic_switch)、
target_space_ids(只能取可见空间 ID)、resolved_question、
focus_refs(来源或事项 ID 数组)、skill_id(只能取技能目录)、missing_fields(缺的字段数组)。
不得发明空间 ID 或技能名。"""


def _fallback(question: str, visible_spaces: list[str], skills: list[str]) -> TurnPlan:
    """确定性降级：不过度检索，不猜首空间；技能取默认事实问答。"""
    default_skill = "fact_answer" if "fact_answer" in skills else (skills[0] if skills else "fact_answer")
    # 目标空间：全量可见（交回上游按选题收窄），但绝不为空——空目标等于猜首空间。
    return TurnPlan.model_validate(dict(
        turn_type="new", target_space_ids=list(visible_spaces),
        resolved_question=question, focus_refs=[], skill_id=default_skill,
        missing_fields=[], plan_source="fallback"))


def _validate_plan(data, question, visible_spaces, skills) -> TurnPlan:
    """校验 LLM 输出：空间/技能白名单 + 严格模型；非法即回退。"""
    plan = TurnPlan.model_validate(data)
    if not set(plan.target_space_ids) <= set(visible_spaces) or plan.skill_id not in skills:
        logger.warning("规划输出含非法空间/技能，回退确定性路由")
        return _fallback(question, visible_spaces, skills)
    return plan


def plan_turn(question: str, *, visible_spaces: list[str], skills: list[str],
              session_ctx: dict | None = None, planner=None) -> TurnPlan:
    """同步规划入口。planner 是可注入的同步可调用 (system, payload)->raw str。

    生产异步链路用 aplan_turn；这里保留同步注入点便于确定性测试与降级验证。
    未注入 planner 时直接走确定性 fallback（不调模型），绝不猜首空间。
    """
    if planner is None:
        return _fallback(question, visible_spaces, skills)
    try:
        payload = json.dumps(dict(
            问题=question, 可见空间=visible_spaces, 技能目录=skills,
            会话焦点=(session_ctx or {}).get("meeting_focus", "")), ensure_ascii=False)
        raw = planner(_PLAN_PROMPT, payload)
        return _validate_plan(json.loads(raw), question, visible_spaces, skills)
    except Exception as exc:
        logger.warning("规划模型故障，回退确定性路由：%s", exc)
        return _fallback(question, visible_spaces, skills)


async def aplan_turn(question: str, *, visible_spaces: list[str], skills: list[str],
                     session_ctx: dict | None = None) -> TurnPlan:
    """异步版本：生产异步链路调用；失败同样回退。"""
    from app.config.settings import settings
    if not settings.llm.configured:
        return _fallback(question, visible_spaces, skills)
    try:
        from app.capability.llm import complete, model_role
        payload = json.dumps(dict(
            问题=question, 可见空间=visible_spaces, 技能目录=skills,
            会话焦点=(session_ctx or {}).get("meeting_focus", "")), ensure_ascii=False)
        with model_role("route"):
            raw = await complete(_PLAN_PROMPT, payload)
        return _validate_plan(json.loads(raw), question, visible_spaces, skills)
    except Exception as exc:
        logger.warning("规划模型故障，回退确定性路由：%s", exc)
        return _fallback(question, visible_spaces, skills)


# ---------------------------------------------------------------- 在线多轮恢复
# 设计纪律（在线多轮问答修复工单第二节）：
# - 还原问题与目标的确定部分由规则算，LLM 只在 use_llm=True 时补语言表述；
# - 规则结果对"目标空间/项目、技能、事实归属"有一票否决权（_guard）：
#   模型输出只能让 resolved_question 更像人话，不能放宽范围或改归属；
# - 模型超时/非法输出一律回退确定性规则，plan_source=fallback。

_CALIBER_WORDS = ("已批", "批复", "当前", "现行", "方案", "草案", "拟定")
_SLOT_PREFIX = ("按", "用", "以", "就", "按照")
_CORRECTION = re.compile(r"(不是.{0,12}[，,]?\s*是|不(?:对|是)|换成|改为|我说的是|应该是)")
_TOPIC_SWITCH = re.compile(
    r"(换个?话题|另(?:一个|外)问题|不说这个|新(?:的)?问题|返点怎么算|返点如何计算)")
_OWNERSHIP = re.compile(r"(这笔钱|那笔钱|这笔预算|属于哪个|是哪个项目|谁(?:的|负责)|归属)")


def _extract_caliber(question: str) -> str:
    for w in _CALIBER_WORDS:
        if w in question:
            return w
    return ""


def _metric_of(ctx: dict, question: str) -> str:
    if ctx.get("metric"):
        return ctx["metric"]
    from app.agent.harness.skills import compare
    # 现场检查点（compare 澄清出口）常把 metric 留空，但原任务里有指标词
    # （"甲乙谁的投放预算高"）。只看本轮短问"那乙项目当前有多少"会丢指标，
    # 检索召回到事项数量/负责人而非预算金额。按问句→原任务→还原问题的顺序
    # 取指标，长词优先（"投放预算"胜过"预算"）。
    for text in (question, ctx.get("original_task", ""),
                 ctx.get("resolved_question", "")):
        terms = [t for t in compare._METRIC_TERMS if t in str(text)]
        if terms:
            terms.sort(key=len, reverse=True)
            return terms[0]
    return ""


def _aliases(ctx: dict) -> list[tuple[str, str]]:
    pairs = list(ctx.get("aliases") or [])
    try:
        from app.agent.harness.skills.compare import known_projects
        pairs.extend(known_projects())
    except Exception:
        pass
    return pairs


def _named_project(question: str, ctx: dict) -> str:
    allowed = set(ctx.get("scope_projects") or []) | set(ctx.get("target_projects") or [])
    hits = []
    for alias, pid in _aliases(ctx):
        if alias and (not allowed or pid in allowed) and alias in question:
            hits.append((len(alias), pid))
    return max(hits)[1] if hits else ""


def _space_for_project(pid: str, ctx: dict, visible: list[str]) -> str:
    """只把已选且可见的空间当目标；映射失败不猜首空间。"""
    pool = set(visible) & set(ctx.get("selected_spaces") or visible)
    for space in ctx.get("target_space_ids") or []:
        if space in pool and (pid in space or space.endswith(pid.replace("proj_", ""))):
            return space
    for space in pool:
        if pid in space or space.endswith(pid.replace("proj_", "")):
            return space
    return ""


def _base_plan(question: str, ctx: dict, visible: list[str], skills: list[str]) -> TurnPlan:
    q = (question or "").strip()
    original = ctx.get("original_task") or ""
    skill = ctx.get("original_skill") or "fact_answer"
    targets = list(ctx.get("target_projects") or [])
    spaces = list(ctx.get("target_space_ids") or [])
    if not spaces:
        spaces = list(visible)
    metric = _metric_of(ctx, q)
    caliber = _extract_caliber(q) or ctx.get("caliber", "")
    resolved = q
    intent = ""
    focus_refs: list[str] = []
    focus_intent = ""

    if not original:
        return TurnPlan(turn_type="new", target_space_ids=list(visible),
                        resolved_question=q, skill_id="fact_answer",
                        plan_source="rule", metric=metric)

    if _TOPIC_SWITCH.search(q):
        return TurnPlan(turn_type="topic_switch", target_space_ids=list(visible),
                        resolved_question=q, skill_id="fact_answer",
                        plan_source="rule", metric=metric)

    # 纠正：匹配现有候选，不凭空生成来源。被"不是"否定的片段先剔除，
    # 否则"不是预算会，是返点那场"会先命中"预算会"而选错场。
    if _CORRECTION.search(q):
        negated = ""
        neg = re.search(r"不是(.{1,12}?)[，,]?\s*是", q)
        if neg:
            negated = neg.group(1)
        for cand in ctx.get("candidates") or []:
            label = str(cand.get("label") or "")
            head = label[:2]
            if negated and (negated in label or label in negated or (head and head in negated)):
                continue
            if (head and head in q) or str(cand.get("id")) in q:
                focus_refs = [str(cand.get("id"))]
                resolved = original + f"（选：{focus_refs[0]}）"
                return TurnPlan(turn_type="correction",
                                target_space_ids=[s for s in spaces if s in visible],
                                resolved_question=resolved, focus_refs=focus_refs,
                                skill_id=skill, plan_source="rule",
                                original_task=original, original_skill=skill,
                                target_projects=targets, metric=metric,
                                candidate_label=label)
        # 没匹配到候选：当作最小追问，不猜。
        return TurnPlan(turn_type="follow_up",
                        target_space_ids=[s for s in spaces if s in visible],
                        resolved_question=q, focus_refs=[], skill_id=skill,
                        plan_source="rule", original_task=original,
                        original_skill=skill, target_projects=targets,
                        metric=metric, missing_fields=["候选"])

    # 指代归属：绑定上轮实际采用的证据，不按数值搜索替代品。
    if _OWNERSHIP.search(q) and (ctx.get("fact_ownership") or []):
        fact = ctx["fact_ownership"][-1]
        ref = str(fact.get("id") or "")
        focus_intent = "ownership"
        focus_refs = [ref] if ref else []
        fid = fact.get("project") or ""
        fspace = fact.get("space") or ""
        use_spaces = [fspace] if fspace in visible and fspace in set(ctx.get("selected_spaces") or visible) else []
        # 还原问题既保留"问归属"的意图，又带上上轮指标与证据定位符：
        # 指标让检索命中同一事项，定位符让裁决锁死该条目而非同金额替代品。
        subject = metric or "该事项"
        resolved = f"{subject}（依据：{ref}）属于哪个项目？" if ref else q
        return TurnPlan(turn_type="follow_up",
                        target_space_ids=use_spaces or [s for s in spaces if s in visible],
                        resolved_question=resolved, focus_refs=focus_refs,
                        skill_id="fact_answer", plan_source="rule",
                        original_task=original, original_skill=skill,
                        target_projects=[fid] if fid else targets,
                        metric=metric or fact.get("metric", ""),
                        caliber=fact.get("caliber", ""), focus_intent=focus_intent)

    explicit = _named_project(q, ctx)
    # 显式对象收窄优先于补槽："那乙项目当前有多少？"是追问、不是补口径，
    # 目标必须从双方缩到乙，且继承上轮指标。只有完全没有点名对象时
    # （"按当前已批的投放预算比。"）才走补槽继承双方。
    if explicit:
        one_space = _space_for_project(explicit, ctx, visible)
        use_spaces = [one_space] if one_space else [s for s in spaces if s in visible]
        resolved = f"{explicit}当前的{metric}是多少？" if metric else q
        return TurnPlan(turn_type="follow_up", target_space_ids=use_spaces,
                        resolved_question=resolved, skill_id="fact_answer",
                        plan_source="rule", original_task=original,
                        original_skill=skill, target_projects=[explicit],
                        metric=metric, caliber=caliber)

    # 补槽：澄清不是新问题，继承原任务/技能/双方，只补口径。
    no_question_word = not any(w in q for w in ("？", "?", "吗", "呢", "多少", "谁", "什么"))
    has_caliber = bool(_extract_caliber(q))
    slot = (no_question_word and (has_caliber or ctx.get("step") == "await_caliber")) or \
           (q.startswith(_SLOT_PREFIX) and has_caliber)
    if slot:
        resolved = f"{original}{q}"
        return TurnPlan(turn_type="slot_fill",
                        target_space_ids=[s for s in spaces if s in visible],
                        resolved_question=resolved, skill_id=skill,
                        plan_source="rule", original_task=original,
                        original_skill=skill, target_projects=targets,
                        metric=metric, caliber=caliber, missing_fields=[])

    # 其余短追问：继承任务与对象，不发明新目标。
    return TurnPlan(turn_type="follow_up",
                    target_space_ids=[s for s in spaces if s in visible],
                    resolved_question=f"{original}{q}" if len(q) <= 12 else q,
                    skill_id=skill, plan_source="rule", original_task=original,
                    original_skill=skill, target_projects=targets,
                    metric=metric, caliber=caliber)


def _llm_plan(system: str, payload: str) -> str:
    """同步 LLM 规划钩子；测试可注入替身。生产异步链路走 aresolve_turn。"""
    raise RuntimeError("同步规划未注入")


def _guard(base: TurnPlan, plan: TurnPlan, ctx: dict, visible: list[str]) -> TurnPlan:
    """模型只能改语言表述；范围、技能、归属以规则结果为准。"""
    if set(plan.target_space_ids) <= set(visible) and plan.skill_id in _SKILLS_FALLBACK(ctx):
        # 归属追问的还原问题带证据定位符（"该事项（依据：SRC）属于哪个项目？"），
        # 是裁决层锁定"这笔钱本身"、排除同金额替代品的锚点。模型常把它改回
        # 原话（"这笔钱是哪个项目的？"），一旦抹掉锚点就退化为全局检索、
        # 当轮证据为空 → no_evidence。归属场景保留规则的还原问题与证据锚点，
        # 只让模型润色非归属轮次的表述。
        if base.focus_intent != "ownership":
            base.resolved_question = plan.resolved_question
        base.plan_source = "llm+guard"
    return base


def _SKILLS_FALLBACK(ctx: dict) -> set[str]:
    return {"fact_answer", "compare", "source_trace", "clarify_confirm"}


def resolve_turn(question: str, *, context: dict, visible_spaces: list[str],
                 skills: list[str] | None = None, planner=None,
                 use_llm: bool = False) -> TurnPlan:
    """共享轮次求解：规则生成确定性基线，LLM 最多润色一次。

    空目标、模型故障、非法 ID 都保留任务并回退规则，不猜首空间。
    """
    ctx = context or {}
    base = _base_plan(question, ctx, list(visible_spaces), list(skills or []))
    if not base.target_space_ids:
        base.target_space_ids = list(visible_spaces)
    if not use_llm:
        return base
    try:
        payload = json.dumps(dict(
            问题=question, 原任务=ctx.get("original_task", ""),
            目标项目=base.target_projects, 目标空间=base.target_space_ids,
            可见空间=visible_spaces, 技能=base.skill_id,
            指标=base.metric, 口径=base.caliber), ensure_ascii=False)
        raw = (planner or _llm_plan)(_PLAN_PROMPT, payload)
        candidate = _validate_plan(json.loads(raw), question, visible_spaces,
                                   list(skills or list(_SKILLS_FALLBACK(ctx))))
        return _guard(base, candidate, ctx, visible_spaces)
    except Exception as exc:
        logger.warning("轮次规划模型故障，回退确定性规则：%s", exc)
        base.plan_source = "fallback"
        return base


async def aresolve_turn(question: str, *, context: dict, visible_spaces: list[str],
                        skills: list[str] | None = None,
                        session_ctx: dict | None = None) -> TurnPlan:
    """生产异步规划入口：每轮自然语言最多一次模型调用，规则始终守底。"""
    from app.config.settings import settings
    base = resolve_turn(question, context=context, visible_spaces=visible_spaces,
                        skills=skills)
    if not settings.llm.configured:
        base.plan_source = "rule" if base.plan_source == "rule" else base.plan_source
        return base
    try:
        from app.capability.llm import complete, model_role
        payload = json.dumps(dict(
            问题=question, 原任务=base.original_task, 还原问题=base.resolved_question,
            轮次=base.turn_type, 目标项目=base.target_projects,
            目标空间=base.target_space_ids, 可见空间=visible_spaces,
            技能=base.skill_id, 指标=base.metric, 口径=base.caliber), ensure_ascii=False)
        with model_role("route"):
            raw = await complete(_PLAN_PROMPT, payload)
        candidate = _validate_plan(json.loads(raw), question, visible_spaces,
                                   list(skills or list(_SKILLS_FALLBACK(context))))
        return _guard(base, candidate, context, visible_spaces)
    except Exception as exc:
        logger.warning("轮次规划模型故障，回退确定性规则：%s", exc)
        base.plan_source = "fallback"
        return base

