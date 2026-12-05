"""执行轨迹落盘：把一次运行的 state 拍成可回放的 JSON。

借鉴 DevPilot 的 steps 轨迹（名称/状态/耗时/摘要），但不引入 LangGraph
checkpoint——这里只在运行结束时写一次完整快照，不做节点级断点续跑。

两条纪律：
1. 落盘失败绝不影响回答（try/except 吞掉，只记日志）——可观测性是加分项，
   不是主链路的依赖项；
2. 摘要里的 key 一律脱敏，不把 DSN / API key 写进 runs/traces。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from app.config.settings import settings

logger = logging.getLogger(__name__)

TRACE_DIR = settings.paths.runs_dir / "traces"
_SECRET_KEY = re.compile(r"(?i)(api[_-]?key|token|password|dsn|secret)")


def _json_safe(value):
    """state 理论上是 JSON 安全的；兜底处理 Path / datetime 等漏网类型。

    对键名脱敏而不是对文本做正则替换——后者会破坏 JSON 结构。
    """
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {
            str(k): ("***" if _SECRET_KEY.search(str(k)) else _json_safe(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return str(value)


def _steps_from(state: dict) -> list[dict]:
    """从工具留痕派生 steps；没有独立计时的阶段记 0，不编造耗时。"""
    steps: list[dict] = [{
        "name": "triage",
        "status": "ok" if state.get("asked_project") else "skipped",
        "duration_ms": 0,
        "summary": f"project={state.get('asked_project', '')} intent={state.get('intent', '')} scenario={state.get('scenario', '')}",
    }]
    for result in state.get("tool_results") or []:
        data = result.get("data") or {}
        steps.append({
            "name": result.get("name", "?"),
            "status": "ok" if result.get("ok") else "error",
            "duration_ms": result.get("duration_ms", 0),
            "summary": (
                f"{result.get('error_type', 'error')}"
                if not result.get("ok")
                else f"backend={data.get('backend', '')} count={data.get('count', 0)}"
            ),
        })
    steps.append({
        "name": "verify",
        "status": "ok" if state.get("sufficient") else "insufficient",
        "duration_ms": 0,
        "summary": f"verdict={state.get('verdict', '')} retryable={state.get('retryable', False)} evidence={len(state.get('evidence') or [])}",
    })
    steps.append({
        "name": "answer",
        "status": "ok" if state.get("backend") else "skipped",
        "duration_ms": 0,
        "summary": f"backend={state.get('backend', '')} reply_chars={len(state.get('reply') or '')}",
    })
    return steps


def write_trace(run_id: str, state: dict) -> str | None:
    """把最终 state 写进 runs/traces/<run_id>.json，返回路径；失败返回 None。"""
    try:
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", run_id)[:120] or "local"
        path = TRACE_DIR / f"{safe_id}.json"
        payload = {
            "run_id": state.get("run_id", run_id),
            "space_id": state.get("space_id", ""),
            "question": state.get("question", ""),
            "user_id": state.get("user_id", ""),
            "as_of_date": state.get("as_of_date", ""),
            "asked_project": state.get("asked_project", ""),
            "intent": state.get("intent", ""),
            "scenario": state.get("scenario", ""),
            "backend": state.get("backend", ""),
            "sufficient": state.get("sufficient", False),
            "verdict": state.get("verdict", ""),
            "publication_status": state.get("publication_status", {}),
            "reply": state.get("reply", ""),
            "wiki_releases": state.get("wiki_releases", {}),
            "reason": state.get("reason", ""),
            "retryable": state.get("retryable", False),
            "rounds": state.get("rounds", 0),
            "replanned": state.get("replanned", False),
            "steps": _steps_from(state),
            "evidence_ids": [i.get("id", "") for i in state.get("evidence") or []],
            # 展示给用户的待选候选（来源 ID 或范围选项），用于核查"第二轮选的是
            # 第一轮实际展示的第几项"。只存 ID，不存正文。
            "scope_options": list(state.get("scope_options") or []),
            "selected_source_id": state.get("selected_source_id", ""),
            "skill": state.get("skill", ""),
            "reader_trace": state.get("reader_trace", []),
            "reader_result": state.get("reader_result", {}),
            # 证据补全三态：按请求关联待答项数、触发原因、三阶段定位符、
            # 委派步数、停止原因与漏项阶段。只记标识与枚举，不记正文/用户原话。
            "completion_mode": state.get("completion_mode", "baseline"),
            "answer_items": state.get("answer_items", []),
            "supplement_trigger": state.get("supplement_trigger", ""),
            "supplement": state.get("supplement", {}),
            "draft_coverage": state.get("draft_coverage", {}),
            "filtered_out": state.get("filtered_out") or [],
            # trace 是受控审计存储，不是公开运行日志；后者只写脱敏 summary。
            "sensitivity": "restricted-audit",
            "retention_policy": "scripts/prune_traces.py",
        }
        from app.service.telemetry import summary
        payload['metrics']=summary()
        text = json.dumps(_json_safe(payload), ensure_ascii=False, indent=2)
        path.write_text(text, encoding="utf-8")
        return str(path)
    except Exception as exc:  # 可观测性不阻塞主链路
        logger.warning("trace 落盘失败 run=%s: %s", run_id, exc)
        return None
