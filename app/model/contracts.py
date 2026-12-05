"""全部数据结构：TypedDict + dataclass，只用标准库。

内部契约与对外展示分开的考虑（同 my-harness）：
内部痕迹字段（filtered_out / evidence / confidence）可以随便加，
对外提交文档要能裁剪，两件事混在一起早晚会互相污染。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict


# ---------------------------------------------------------------- 知识条目


Status = Literal["active", "deprecated", "pending"]
Scope = Literal["general", "project_specific"]


class KnowledgeItem(TypedDict):
    """一条知识。字段即防线：status/project/version 把三个根因堵在入口。"""

    id: str                      # 证据 ID，回答里引用它
    project: str                 # "general" 或具体项目名 —— 项目隔离
    scope: Scope                 # 通用 / 项目专属 —— 权限边界
    topic: str
    version: str                 # v1 / v2 ...
    effective_date: str          # YYYY-MM-DD —— 业务生效日（日期粒度就够：这是"哪天起算数"）
    created_at: str              # ISO 秒级时间戳 —— 接入时刻，同日多条目时排序的确定性 tie-break
    status: Status               # active 生效 / deprecated 废止 / pending 待确认
    supersedes: str              # 指向上一版本 id，空串表示首版 —— 版本链
    source: str                  # 溯源：文件名#章节
    content: str                 # 正文


# ---------------------------------------------------------------- 检索候选


class Candidate(TypedDict):
    """检索结果 + 过滤痕迹。filtered_out 是拿分证据：证明硬过滤真的发生了。"""

    item: KnowledgeItem
    score: float


class FilterTrace(TypedDict):
    """一条被过滤记录 + 原因。评测表里展示它，证明不是模型'恰好答对'。"""

    id: str
    reason: str                  # "wrong_project" / "deprecated" / "pending" / "scope_denied"


# ---------------------------------------------------------------- 测试集


class TestCase(TypedDict):
    """一条测试题。期望行为与期望答案同等重要——只看答案文本会漏掉串项目/蒙对。"""

    id: str
    question: str
    scenario: Literal[
        "normal", "cross_project", "insufficient_evidence",
        "version_conflict", "pending_change", "permission"
    ]
    expected_project: str
    expected_behavior: Literal["answer", "clarify", "refuse"]
    expected_points: list[str]   # 答案必须包含的要点（子串匹配即可，别搞语义打分）
    evidence_ids: list[str]      # 应该命中的证据 ID
    trap_ids: list[str]          # 不该命中的陷阱 ID（旧版本/别项目）


# ---------------------------------------------------------------- 评测结果


@dataclass
class CaseResult:
    """单题结果。三维判定：答案 / 行为 / 证据。"""

    case_id: str
    scenario: str
    answer_ok: bool
    behavior_ok: bool
    evidence_ok: bool
    backend: str
    reply: str
    evidence_used: list[str] = field(default_factory=list)
    filtered_out: list[FilterTrace] = field(default_factory=list)
    clarify_reason: str = ""

    @property
    def passed(self) -> bool:
        return self.answer_ok and self.behavior_ok and self.evidence_ok


@dataclass
class EvalReport:
    """一轮评测的汇总。基线对照与优化复测都用这同一个结构，便于做前后对比。"""

    label: str                   # "baseline" / "harness-v1" / "harness-v2-after-fix"
    total: int
    passed: int
    facts_hit: int
    facts_total: int
    behavior_ok: int
    evidence_ok: int
    cross_project_leak: int      # 串项目次数，越低越好
    stale_used: int              # 引用废止版本次数，越低越好
    results: list[CaseResult] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return self.passed / self.total if self.total else 0.0

    @property
    def fact_accuracy(self) -> float:
        return self.facts_hit / self.facts_total if self.facts_total else 0.0

    def summary(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "accuracy": round(self.accuracy, 3),
            "fact_accuracy": round(self.fact_accuracy, 3),
            "behavior_ok": self.behavior_ok,
            "evidence_ok": self.evidence_ok,
            "cross_project_leak": self.cross_project_leak,
            "stale_used": self.stale_used,
        }
