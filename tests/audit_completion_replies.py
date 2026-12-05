"""只读复核开发集：区分答案可见引用、检索命中与澄清，不改原始计分。"""
import argparse
import json
import math
import re
from pathlib import Path


def audit(data, fixture):
    tasks = {t["id"]: t for t in [*fixture["tasks"], fixture["short_control"]]}
    metrics = {}
    for group in "ABC":
        runs = [r for r in data["runs"] if r["group"] == group and r["task_id"] != "LF-SHORT"]
        shown = supported = expected = clarifications = banned = complete = 0
        durations, tokens = [], []
        for r in runs:
            t, reply = tasks[r["task_id"]], r["reply"]
            durations.append(r["trace_summary"]["duration_ms"])
            tokens.append(sum(u["prompt_tokens"] + u["completion_tokens"] for u in r["provider_usage"]))
            banned += int(any(x in reply for x in t.get("unacceptable", [])))
            complete += int(r["coverage"] == 1)
            if t.get("expected_behavior") == "clarify":
                clarifications += int(r["coverage"] == 1)
                continue
            cited = set(re.findall(r"(?:\[|〔)(KB-[\w-]+)(?:\]|〕)", reply))
            slices = [s for src in t["sources"] for s in src["slices"]
                      if s["active"] and s["id"] in cited and s["id"] in r["evidence_ids"]]
            for point in t["required_points"]:
                expected += 1
                if point in reply:
                    shown += 1
                    supported += int(any(point in s["content"] for s in slices))
        metrics[group] = dict(长题运行数=len(runs),完整运行数=complete,应答事实要点=expected,
            已呈现事实要点=shown,已呈现且有可见引用支持=supported,澄清字面命中次数=clarifications,
            禁止措辞命中次数=banned,请求耗时P95毫秒=sorted(durations)[math.ceil(.95*len(runs))-1],
            单请求最高实耗令牌=max(tokens),每完整运行摊销令牌=sum(tokens)/complete if complete else None)
    return metrics


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("report", type=Path)
    args = p.parse_args()
    fixture = Path(__file__).parent / "fixtures/harness_longform/tasks.json"
    data = json.loads(args.report.read_text(encoding="utf8"))
    if not data.get("rubric_version"):
        fixture = fixture.with_name("tasks-v1.json")
    metrics = audit(data, json.loads(fixture.read_text(encoding="utf8")))
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
