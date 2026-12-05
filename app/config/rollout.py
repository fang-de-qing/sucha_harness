"""放量开关：旧路径 → 影子 → 单空间灰度 → 扩大。

只从环境变量读取，默认值保持现有行为（legacy），避免本地测试被灰度态改变。
影子模式只读：不消费正式待办、不写反馈/确认、不向用户返回结论；
但它仍写受控 trace，供审计核对。
"""
from __future__ import annotations

import os

MODES = ("legacy", "shadow", "canary", "expanded")


def mode() -> str:
    value = os.getenv("HARNESS_ROLLOUT_MODE", "legacy").strip().lower()
    return value if value in MODES else "legacy"


def is_shadow() -> bool:
    return mode() == "shadow"


def old_path_only() -> bool:
    return os.getenv("HARNESS_USE_LEGACY_PIPELINE", "false").strip().lower() == "true"


def source_read_enabled() -> bool:
    return os.getenv("HARNESS_NEW_SOURCE_READ", "true").strip().lower() == "true"


def reader_enabled() -> bool:
    return os.getenv("HARNESS_READER_ENABLED", "true").strip().lower() == "true"


# 证据补全三态（方案第 3 节）：
# baseline        = 原样（无待答项、无成文覆盖、无补证）
# coverage_only   = 主控待答项 + 成文覆盖，禁止补证 Worker
# coverage_plus   = 与 coverage_only 相同，但真实缺口可触发补证 Worker
# 生产默认 baseline；补证必须显式打开，客户端不能改变它。
EVIDENCE_MODES = ("baseline", "coverage_only", "coverage_plus")


def evidence_completion_mode() -> str:
    value = os.getenv("HARNESS_EVIDENCE_COMPLETION_MODE", "baseline").strip().lower()
    return value if value in EVIDENCE_MODES else "baseline"


def coverage_enabled() -> bool:
    return evidence_completion_mode() in ("coverage_only", "coverage_plus")


def supplement_enabled() -> bool:
    return evidence_completion_mode() == "coverage_plus" and reader_enabled()


def first_read_pages() -> int:
    """首读页大小：A/B/C 三组必须相同，不再随补证开关变化。

    默认 1：长文缺口留在未查页里，coverage_only 才看得出缺项、
    coverage_plus 才补得到；baseline 仍走旧 1/20 分支，行为不变。
    """
    try:
        return max(1, int(os.getenv("HARNESS_FIRST_READ_PAGES", "1")))
    except ValueError:
        return 1


def abc_fixed_first_read() -> bool:
    """实验专用：让 baseline 也用统一首读页数，保证 A/B/C 同材料。

    生产默认关闭，baseline 保持旧 1/20 行为；仅配对驱动显式打开。
    """
    return os.getenv("HARNESS_ABC_FIXED_FIRST_READ", "false").strip().lower() == "true"


def paired_first_pages() -> bool:
    """是否处于同首读配对实验：覆盖模式或显式实验开关。"""
    return coverage_enabled() or abc_fixed_first_read()


def active_mode_report() -> dict:
    """启动时输出实际生效模式，供部署核对。"""
    return dict(
        rollout=mode(), evidence_completion=evidence_completion_mode(),
        coverage=coverage_enabled(), supplement=supplement_enabled(),
        first_read_pages=first_read_pages(),
        reader_flag=reader_enabled(), source_read=source_read_enabled(),
        legacy_pipeline=old_path_only(),
    )


def canary_spaces() -> set[str]:
    return {x.strip() for x in os.getenv("HARNESS_CANARY_SPACES", "").split(",") if x.strip()}


def allows_space(space_id: str) -> bool:
    m = mode()
    if m in ("legacy", "shadow", "expanded"):
        return True
    return space_id in canary_spaces()
