"""compare 技能的比较裁决：数值关系由规则算，不交给 LLM 比大小。

输入是闸门裁决后的 evidence（已按身份裁过），输出一段确定性结论文本，
由 answer_step 注入证据包。不能证明"同指标、同期间、同口径、同单位、
两侧齐备"时返回 None，让主链走缺项澄清——绝不臆造比较结果。

三条硬约束：
1. 归属只认条目自身的 project 字段，不从正文或问题里的"甲/乙"猜——
   那是旧实现把"乙方案 280 万"当成"甲当前 180 万"对侧的根因。
2. "未点名"才可以沿用已选范围；"点名但不在已选范围"不能替换成别的项目。
3. 数值必须绑定到所问指标所在的原句：同一句里"押金 10 万元，预算
   300 万元"问预算时取 300，不取第一个数 10。
"""
from __future__ import annotations

import re

# 金额/百分比/整数：180万元 / 250万元 / 3% / 10万元 / 10万
# 不把"年"当可比较单位：2026年度是年份，不是可比数值。
_NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(万元|亿元|万|亿|元|%|个百分点|天|个月|次)")
_CLAUSE = re.compile(r"[，,；;。！？!?\n、]")
# 期间细化到季度/月：2025年、2025年一季度、2025年第4季度、2025年Q1、
# 2025年12月都算不同期间；同年不同季度不能再被压平成"2025年"。
_PERIOD = re.compile(
    r"(?:(?:19|20)\d{2})\s*(?:年度?|年)"
    r"(?:\s*(?:第\s*[1-4一二三四]\s*季度|[1-4一二三四]\s*季度|Q\s*[1-4]))?"
    r"(?:\s*(?:第\s*)?(?:1[0-2]|[1-9])\s*月)?"
)
_QUALIFIER = ("当前", "现行", "方案", "草案", "已批", "批复", "决议", "拟定")
_UNDECIDED = re.compile(r"(未定|待定|未确定|尚未确定|不确定|暂无|尚无|未明确|未公布|待确认|另行确定)")
# 能"拥有"数值的具体指标；不收"金额/周期"这类泛词，避免"预算批复金额300万"
# 把预算误判成归属不唯一。
_OWNER_TERMS = (
    "投放预算", "预算", "押金", "保证金", "结算周期", "回款周期", "返点",
    "限额", "额度", "账期", "单价", "成本", "费用", "收入", "支出",
    "销量", "数量", "次数", "天数", "时长", "折扣",
)

# 指标词表按"长词优先"匹配；问句里出现多个不同指标时拒绝排名。
# 这里不设泛化正则：宁可拒答，也不把无指标或错指标的数字拿来比较。
_METRIC_TERMS = (
    "投放预算", "结算周期", "回款周期", "保证金",
    "预算", "押金", "返点", "限额", "额度", "周期", "账期",
    "单价", "成本", "费用", "金额", "收入", "支出", "销量",
    "数量", "次数", "天数", "时长", "折扣",
)


# 高低排名才需要数值绑定与规则比较；"分别是什么/各是多少"是并列取两侧事实，
# 文本枚举值（季结/月结、直营/代理）也要保留，不能走 require_value 数值过滤。
# 单字"多/少"不收：它会把"多少/各是多少"这类疑问误判成排名。
_RANK_WORDS = ("哪个", "谁", "高", "低", "大", "小", "更", "差",
               "优于", "低于", "超过", "大于", "小于", "最多", "最少", "最高", "最低")
_STRONG_RANK = ("更", "高", "低", "大", "小")  # 并列词同时带这些词时仍算排名
_PARALLEL_WORDS = ("分别", "各是", "各为", "各多少", "各是什么", "分别是", "各是多少")


def is_ranking(question: str) -> bool:
    """是否要求排出高低；并列事实查询（分别/各是多少）只取两侧事实。

    - "甲和乙的结算周期分别是什么" → False（并列取数，文本值也要保留）；
    - "甲和乙各是多少" → False（"多少"是疑问词，不是"更多"）；
    - "甲项目和乙项目谁预算高" → True（高低比较，需数值绑定）；
    - "分别谁更高" → True（并列词带强比较词，仍是排名）。
    """
    q = question or ""
    parallel = any(w in q for w in _PARALLEL_WORDS)
    strong = any(w in q for w in _STRONG_RANK)
    if parallel and not strong:
        return False
    return any(w in q for w in _RANK_WORDS)


def known_projects() -> list[tuple[str, str]]:
    """项目 ID → 显示别名；失败时回退 bootstrap，绝不猜。"""
    try:
        from app.agent.workflow.triage import _known_projects_mysql
        result = _known_projects_mysql()
        if result:
            return result
    except Exception:
        pass
    from pathlib import Path
    import json
    boot = Path(__file__).resolve().parents[4] / "config" / "bootstrap.json"
    try:
        data = json.loads(boot.read_text(encoding="utf-8"))
        return [(p.get("project_id", ""), (p.get("display") or p.get("project_id", "")).strip())
                for p in data.get("projects", []) if p.get("project_id")]
    except Exception:
        return []


def _project_labels(pairs: list[tuple[str, str]]) -> dict[str, str]:
    return {pid: alias for pid, alias in pairs}


def _asked_metrics(question: str) -> list[str]:
    """问句里的指标；长词优先，被长词包含的短词不算第二个指标。"""
    q = question or ""
    hits = [term for term in _METRIC_TERMS if term in q]
    kept = [term for term in sorted(hits, key=len, reverse=True)
            if not any(term != longer and term in longer for longer in hits)]
    return sorted(kept, key=q.index)


def resolve_targets(question: str, scope_projects: list[str],
                    known: list[tuple[str, str]] | None = None) -> dict:
    """解析比较对象，区分"没点名"与"点名了但没勾选"。

    - 没点名 → 沿用完整已选集合（旧行为，供"这两个谁高"使用）；
    - 点名且在已选范围 → 只比较点名对象，第三侧不能补缺；
    - 点名但不在已选范围 → 不替换对象，未勾选项单独报出，交主控提示扩选
      或按权限边界处理，绝不能退回去比较别的项目。
    """
    selected = sorted({p for p in (scope_projects or []) if p and p != "general"})
    pairs = known if known is not None else known_projects()
    labels = _project_labels(pairs)
    if not selected:
        return dict(targets=[], named=[], unselected=[], labels=labels)

    # 显示名/项目 ID 都要匹配；长别名优先，避免"项目"短词抢先命中。
    mentions = []
    for pid, alias in pairs:
        for name in {alias, pid}:
            if name and name in (question or ""):
                mentions.append((name, pid))
                break
    ordered = sorted(mentions, key=lambda x: len(x[0]), reverse=True)
    kept: list[tuple[str, str]] = []
    for name, pid in ordered:
        if any(name != longer and name in longer for longer, _ in kept):
            continue
        kept.append((name, pid))

    named = sorted({pid for _, pid in kept})
    if not named:
        return dict(targets=selected, named=[], unselected=[], labels=labels)
    unselected = [pid for pid in named if pid not in selected]
    targets = [pid for pid in selected if pid in named]
    return dict(targets=targets, named=named, unselected=unselected, labels=labels)


def parse_targets(question: str, scope_projects: list[str],
                  known: list[tuple[str, str]] | None = None) -> list[str]:
    """用户点名且在已选范围内的项目；未点名时退回完整已选集合。"""
    return resolve_targets(question, scope_projects, known)["targets"]


def label_for(pid: str, pairs: list[tuple[str, str]] | None = None) -> str:
    """只用于可读别名展示，不参与归属判断。"""
    pairs = pairs if pairs is not None else known_projects()
    return _project_labels(pairs).get(pid, pid)


def _normalize_unit(unit: str) -> str:
    """10万 与 10万元 视为同单位，避免纯写法差异冒充不可比。"""
    return {"万": "万元", "亿": "亿元"}.get(unit, unit)


def _legacy_value(item: dict, text: str) -> dict | None:
    """无指标场景的兼容取值（外部旧调用；decide 不走这条路）。"""
    periods = _PERIOD.findall(text)
    period = periods[0] if periods else ""
    m = _NUM.search(text)
    if not m:
        return None
    return dict(value=float(m.group(1)), unit=_normalize_unit(m.group(2)),
                qualifier=_qualifier(text[:m.start()]), period=period,
                topic=item.get("topic", "") or "")


def _qualifier(text: str) -> str:
    """取数值前最近的口径词：当前/方案/已批/草案……；无则空串。"""
    hits = [(text.rfind(q), q) for q in _QUALIFIER if q in text]
    return max(hits)[1] if hits else ""


def _undecided_after(clause: str, hit: re.Match) -> bool:
    """指标后面紧跟"未定/待定/暂无"等，说明该指标没有可比数值。"""
    return bool(_UNDECIDED.search(clause[hit.end():hit.end() + 8]))


def _other_metric_between(clause: str, metric: str, start: int, end: int) -> bool:
    """指标与数值之间夹了另一个具体指标 → 这个数不属于所问指标。"""
    segment = clause[start:end]
    return any(term != metric and re.search(re.escape(term), segment)
               for term in _OWNER_TERMS)


def _value(item: dict, metric: str = "") -> dict | None:
    """把数值绑定到指标所在的原句；同句多个数值/多口径视为不可绑定。

    只在 metric 出现的小句里找数：先取指标之后的第一个数，指标后无数才
    回退到指标前紧邻的数。期间也只取同一小句，避免跨句串期。
    """
    text = item.get("content", "") or ""
    if not metric:
        return _legacy_value(item, text)

    found: list[dict] = []
    for clause in _CLAUSE.split(text):
        clause = clause.strip()
        if not clause:
            continue
        periods = sorted(set(_PERIOD.findall(clause)))
        if len(periods) > 1:
            continue  # 同一小句混了多个期间， refusing 比猜一个安全
        period = periods[0] if periods else ""

        for hit in re.finditer(re.escape(metric), clause):
            if _undecided_after(clause, hit):
                continue  # "预算未定另收押金30万"：预算无值，不能借押金的数
            tail = clause[hit.end():]
            after = list(_NUM.finditer(tail))
            if len(after) > 1:
                continue  # "预算300万元至400万元"这类区间不可取单值
            if after:
                num = after[0]
                num_end = hit.end() + num.end()
                if _other_metric_between(clause, metric, hit.end(), num_end):
                    continue
            else:
                head = clause[max(0, hit.start() - 12):hit.start()]
                before = list(_NUM.finditer(head))
                if len(before) != 1:
                    continue
                num = before[0]
                num_end = max(0, hit.start() - 12) + num.end()
                if _other_metric_between(clause, metric, num_end, hit.start()):
                    continue

            # 口径词必须紧邻指标/数值；同窗口出现两个不同口径就拒答。
            win_start = max(0, hit.start() - 8)
            win_end = min(len(clause), max(num_end, hit.end()) + 2)
            quals = {q for q in _QUALIFIER if q in clause[win_start:win_end]}
            if quals & {"已批", "批复"}:
                if re.search(r"尚未|未批复|待批复|非已批|未经|待确认", clause):
                    continue
                quals = (quals - {"批复", "当前", "现行"}) | {"已批"}
            if len(quals) > 1:
                continue

            found.append(dict(
                value=float(num.group(1)), unit=_normalize_unit(num.group(2)),
                qualifier=next(iter(quals)) if quals else "", period=period,
                topic=item.get("topic", "") or "",
            ))

    if not found:
        return None
    first = found[0]
    for other in found[1:]:
        if tuple(other[k] for k in ("value", "unit", "qualifier", "period")) != \
                tuple(first[k] for k in ("value", "unit", "qualifier", "period")):
            return None  # 同一条目里同指标出现多个不同数值，不排名
    return first


def _side_items(evidence: list[dict], targets: list[str], metric: str, question: str = "") -> dict[str, list[dict]]:
    """各侧样本：只按条目自身 project 归属；空 project 不参与。"""
    wanted = set(targets)
    sides: dict[str, list[dict]] = {pid: [] for pid in targets}
    for item in evidence:
        pid = item.get("project") or ""
        if pid not in wanted:
            continue
        if item.get("status", "active") != "active" or not item.get("active", True):
            continue
        v = _value(item, metric)
        if not v or (any(q in question for q in ("已批", "批复")) and v["qualifier"] != "已批"):
            continue
        sides[pid].append({**v, "id": item.get("id", "")})
    return sides


def _side_value(items: list[dict]) -> dict | None:
    """一侧只有一个可比数值才可用；同侧多口径/多值一律不排名。"""
    if not items:
        return None
    first = items[0]
    for other in items[1:]:
        if (other["value"], other["unit"], other["qualifier"], other["period"]) != (
                first["value"], first["unit"], first["qualifier"], first["period"]):
            return None
    return first


def _active_items(evidence: list[dict], pid: str) -> list[dict]:
    return [item for item in evidence
            if (item.get("project") or "") == pid
            and item.get("status", "active") == "active"
            and item.get("active", True)]


def _undecided_projects(evidence: list[dict], targets: list[str], metric: str) -> list[str]:
    """任一侧的同指标被写成未定/待定，整题都不能排名。"""
    out: list[str] = []
    for pid in targets:
        for item in _active_items(evidence, pid):
            for clause in _CLAUSE.split(item.get("content", "") or ""):
                if any(_undecided_after(clause, hit)
                       for hit in re.finditer(re.escape(metric), clause)):
                    out.append(pid)
                    break
            if out and out[-1] == pid:
                break
    return sorted(set(out))


def _ambiguous_projects(evidence: list[dict], targets: list[str], metric: str,
                        undecided: list[str]) -> list[str]:
    """正文提到指标和数值，但数值无法唯一绑到该指标的项目。"""
    out: list[str] = []
    for pid in targets:
        if pid in undecided:
            continue
        for item in _active_items(evidence, pid):
            text = item.get("content", "") or ""
            if metric in text and _NUM.search(text) and _value(item, metric) is None:
                out.append(pid)
                break
    return sorted(set(out))


def incomparable_detail(question: str, evidence: list[dict],
                        targets: list[str] | None = None,
                        known: list[tuple[str, str]] | None = None,
                        labels: dict[str, str] | None = None) -> str:
    """给裁决层用的具体澄清原因；仍不可比时返回空串。

    目前覆盖两种高频误比：指标未定却借别的指标数值排名；同年不同季度
    被压平成同一年。原因里只回显已过权限闸的原文数字，不臆造新值。
    """
    pairs = known if known is not None else known_projects()
    labels = labels if labels is not None else _project_labels(pairs)
    metrics = _asked_metrics(question)
    if len(metrics) != 1:
        return ""
    metric = metrics[0]
    if targets is None:
        targets = parse_targets(question, sorted({e.get("project", "") for e in evidence}), pairs)
    targets = [pid for pid in targets if pid and pid != "general"]
    if len(targets) < 2:
        return ""

    sides = _side_items(evidence, targets, metric, question)
    if any(q in question for q in ("已批", "批复")):
        missing = [labels.get(pid, pid) for pid, items in sides.items() if not items]
        if missing:
            return (f"按已批口径，{'、'.join(missing)}项目未检索到能确认已批{metric}数值的依据，"
                    "不能排名。请补充对应批复记录。")
    undecided = _undecided_projects(evidence, targets, metric)
    if undecided:
        names = "、".join(labels.get(pid, pid) for pid in undecided)
        return (f"{names}项目的{metric}未定，不能排名；"
                f"请提供已确定的{metric}数值，或改问其他指标。")

    vals = {pid: _side_value(items) for pid, items in sides.items()}
    if all(v is not None for v in vals.values()):
        periods = {v["period"] for v in vals.values()}
        if len(periods) > 1 and all(periods):
            parts = [f"{labels.get(pid, pid)}项目{v['period']}{v['value']:g}{v['unit']}"
                     for pid, v in vals.items()]
            tail = ("请确认是否按同一季度比较，或指定要比较的季度。"
                    if all("季度" in p for p in periods) else "请统一期间后重试。")
            return "期间不一致：" + "；".join(parts) + "。" + tail

    ambiguous = _ambiguous_projects(evidence, targets, metric, undecided)
    if ambiguous:
        names = "、".join(labels.get(pid, pid) for pid in ambiguous)
        return (f"{names}项目的{metric}数值无法唯一绑定到原句，不能排名；"
                f"请明确该指标的数值或口径。")
    return ""


def decide(question: str, evidence: list[dict], targets: list[str] | None = None,
           known: list[tuple[str, str]] | None = None) -> str | None:
    """能证明同指标、同期间、同口径、同单位且两侧齐备时才返回结论。

    相等明确答持平；指标未指定/多指标/数值无法绑到指标，或任一维度未
    对齐，返回 None，由主控转澄清/部分答复。
    """
    if not any(k in question for k in ("哪个", "谁", "高", "低", "多", "少", "大", "小", "更", "差")):
        return None
    pairs = known if known is not None else known_projects()
    metrics = _asked_metrics(question)
    if len(metrics) != 1:
        return None
    metric = metrics[0]
    if targets is None:
        targets = parse_targets(question, sorted({e.get("project", "") for e in evidence}), pairs)
    if len(targets) < 2:
        return None
    if _undecided_projects(evidence, targets, metric):
        return None
    sides = _side_items(evidence, targets, metric, question)
    vals = {pid: _side_value(items) for pid, items in sides.items()}
    if any(v is None for v in vals.values()):
        return None
    dims = [tuple(v[k] for k in ("unit", "qualifier", "period")) for v in vals.values()]
    if len(set(dims)) != 1:
        return None
    unit = next(iter(vals.values()))["unit"]
    labels = _project_labels(pairs)
    ranked = sorted(vals.items(), key=lambda kv: kv[1]["value"], reverse=True)
    (hi_pid, hi_v), (lo_pid, lo_v) = ranked[0], ranked[-1]
    hi_name, lo_name = labels.get(hi_pid, hi_pid), labels.get(lo_pid, lo_pid)
    if hi_v["value"] == lo_v["value"]:
        return (f"按生效数据规则比较：{hi_name}项目与{lo_name}项目均为"
                f"{hi_v['value']:g}{unit}，两者持平。")
    return (f"按生效数据规则比较：{hi_name}项目 {hi_v['value']:g}{unit} > "
            f"{lo_name}项目 {lo_v['value']:g}{unit}，{hi_name}项目更高。")
