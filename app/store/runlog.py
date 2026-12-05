"""运行日志：每条问答落一行 JSONL，作为提交材料里的"实际运行证据"。

JSONL 而非 JSON 数组：追加即写一行，不需要读回整个文件再重写；
崩溃也只丢最后一行，不会让整个日志损坏。
"""

from __future__ import annotations

import json
from datetime import datetime

from app.config.settings import settings
from app.model.contracts import EvalReport


def append_run(record: dict) -> None:
    settings.paths.runs_dir.mkdir(parents=True, exist_ok=True)
    path = settings.paths.runs_dir / "runs.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), **record}, ensure_ascii=False) + "\n")


def save_report(report: EvalReport) -> str:
    """保存一轮评测报告，文件名带 label，便于做前后对比。"""
    settings.paths.runs_dir.mkdir(parents=True, exist_ok=True)
    path = settings.paths.runs_dir / f"eval-{report.label}.json"
    payload = {
        "summary": report.summary(),
        "cases": [
            {
                "case_id": r.case_id,
                "scenario": r.scenario,
                "answer_ok": r.answer_ok,
                "behavior_ok": r.behavior_ok,
                "evidence_ok": r.evidence_ok,
                "backend": r.backend,
                "reply": r.reply,
                "evidence_used": r.evidence_used,
                "filtered_out": r.filtered_out,
            }
            for r in report.results
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)
