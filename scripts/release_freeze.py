"""版本冻结：生成一次签收所依据的 manifest.json。

纪律：
- 不覆盖历史 runs/handoff-* 与计分卡；新目录带指纹，天然隔离。
- 不写凭据、令牌、私有答卷正文；模型探针只记型号、耗时与用量。
- 阈值必须在看成绩前写入；负责人签字栏保持空白，不由执行者代签。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config.provenance import release_fingerprint, release_manifest
from app.service.telemetry import measure, summary

IMAGE = "local/wiki-harness:acceptance"


def _docker(args: list[str], timeout: int = 120) -> tuple[int, str]:
    try:
        p = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, (p.stdout or p.stderr).strip()
    except Exception as exc:
        return -1, f"{type(exc).__name__}: {exc}"


def _probe_model() -> dict:
    from app.capability.llm import complete
    with measure() as meter:
        try:
            text = asyncio.run(asyncio.wait_for(
                complete("你是连通性探针。只回复 OK。", "请回复 OK。"), timeout=25))
            ok = text.strip().upper().startswith("OK")
        except Exception as exc:
            return {"real_model": False, "error": type(exc).__name__}
    s = summary(meter)
    return {
        "real_model": ok,
        "probe_reply_ok": ok,
        "duration_ms": s["duration_ms"],
        "usage": {"prompt_tokens": s["prompt_tokens"],
                  "completion_tokens": s["completion_tokens"]},
        "usage_missing": s["usage_missing"],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--skip-container", action="store_true")
    ap.add_argument("--skip-probe", action="store_true")
    args = ap.parse_args()

    manifest = release_manifest()
    fp = manifest["fingerprint"]
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M")
    dst = Path(args.out_dir) if args.out_dir else ROOT / "runs" / f"release-{stamp}-{fp[:8]}"
    dst = dst if dst.is_absolute() else ROOT / dst
    if dst.exists():
        for i in range(2, 20):
            candidate = dst.with_name(f"{dst.name}-{i}")
            if not candidate.exists():
                dst = candidate
                break
    dst.mkdir(parents=True, exist_ok=False)

    image_code, image_id = _docker(["image", "inspect", "--format={{.Id}}", IMAGE])
    container = {"checked": False, "fingerprint": "", "match": None, "error": ""}
    if not args.skip_container:
        if image_code != 0:
            container["error"] = image_id[:300]
        else:
            code, out = _docker(["run", "--rm", IMAGE, "python", "-c",
                                 "from app.config.provenance import fingerprint; print(fingerprint())"], 180)
            if code == 0:
                container = {"checked": True, "fingerprint": out.strip().splitlines()[-1],
                             "match": out.strip().splitlines()[-1] == fp, "error": ""}
            else:
                container["error"] = out[:300]

    probe = {"real_model": False, "skipped": True}
    if not args.skip_probe:
        probe = _probe_model()

    payload = {
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "candidate": manifest,
        "release_fingerprint": release_fingerprint(),
        "image": {"tag": IMAGE, "id": image_id.strip() if image_code == 0 else "",
                  "inspect_error": "" if image_code == 0 else image_id[:300]},
        "container_fingerprint": container,
        "model_probe": probe,
        "trial_order": ["version_freeze", "trace_audit", "reader_ablation",
                        "paired_agent_vs_model", "concurrency_isolation",
                        "container_smoke", "rollback_drill", "signoff"],
        "data_snapshot": {
            "harness_fixture": "tests/fixtures/harness_v2",
            "frozen_20_20": "runs/handoff-20261204-2154/00-frozen-20-20.json",
            "long_form_fixture": "tests/fixtures/harness_longform",
            "note": "长文任务冻结后才可跑消融；不在消融后再改题。",
        },
        # 先定线再看成绩：负责人签字留空，执行者不得代签。
        "pre_registered_gates": {
            "owner": "待负责人签字",
            "observation_window": "同一候选指纹内连续 2 轮，间隔 ≥ 24h",
            "key_point_coverage_min": 0.85,
            "citation_support_min": 1.0,
            "hard_gate_violations_max": 0,
            "request_p95_ms_max": 15000,
            "tokens_per_task_max": 6000,
            "usage_coverage_min": 1.0,
            "note": "未取得真实用量时不得折算成本；样本 < 8 只报观察值，不写生产 SLA。",
        },
        "secrets_policy": "禁写 .env、令牌、请求正文、私有答卷；只记标识与摘要。",
    }
    (dst / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"manifest={dst / 'manifest.json'}")
    print(f"fingerprint={fp[:16]} container_match={container['match']} real_model={probe.get('real_model')}")


if __name__ == "__main__":
    main()
