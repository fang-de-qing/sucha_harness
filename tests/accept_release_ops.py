"""放量收尾取证：并发隔离、容器冒烟与回退演练。

产物写入独立发布目录，不覆盖历史验收文件。真栈 HTTP 双轮沿用已归档结果并记哈希；
并发时序与撤回屏障用内存替身，报告中标明"替身"，不伪装成真实栈结果。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent.harness.control import ask
from app.agent.harness.tools.identity import bind_identity
from app.agent.harness.tools.source import SourceReadArgs, source_read_handler
from app.config.settings import settings
from app.service import session_store

IMAGE = "local/wiki-harness:acceptance"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def _docker(args, timeout=180):
    try:
        p = subprocess.run(["docker", *args], cwd=ROOT, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode, (p.stdout or p.stderr).strip()
    except Exception as exc:
        return -1, f"{type(exc).__name__}: {exc}"


def _concurrency_isolation(out_dir):
    from tests.test_source_isolation import iso_env, DELETED

    # 撤回屏障：第一次可读，第二次来源被撤回后不得再拿到正文。
    def read():
        return source_read_handler(SourceReadArgs(
            viewer_id="u_jia", space_id="space_jia", source_id="SRC-ISO-JIA",
            block_ids=["KB-ISO-001"], page_size=5))

    with iso_env(deleted=DELETED):
        with bind_identity("u_jia", "space_jia"):
            before = read()
    with iso_env(deleted=DELETED, denied={"SRC-ISO-JIA"}):
        with bind_identity("u_jia", "space_jia"):
            after = read()
    before_n = len(before.get("passages") or [])
    after_n = len(after.get("passages") or [])

    # 双用户并发：各自 trace_id 独立，乙空间标记不进甲空间。
    async def one(uid, space, q):
        from tests.test_source_isolation import iso_env as env
        from app.agent.harness.control import run_harness
        from app.service.telemetry import measure
        with env(uid=uid, space=space):
            with measure(route="api/chat") as meter:
                out = await run_harness(f"ops-{uid}", q, user_id=uid, space_id=space,
                                        scope_project="proj_jia" if uid == "u_jia" else "proj_yi")
                return dict(trace_id=meter["trace_id"], reply=out.get("reply", ""))
    async def gather():
        return await asyncio.gather(
            one("u_jia", "space_jia", "甲项目8月29日的隔离来源原文怎么写的？"),
            one("u_yi", "space_yi", "乙项目同日会议讲了什么？"))
    conc = asyncio.run(gather())

    real_http = ROOT / "runs/handoff-20261204-2154/02-http-dual-turn.json"
    prior = json.loads(real_http.read_text(encoding="utf-8")) if real_http.is_file() else {}
    trace_audit = out_dir / "trace-audit.json"
    audit = json.loads(trace_audit.read_text(encoding="utf-8")) if trace_audit.is_file() else {}

    result = {
        "real": {
            "http_dual_turn": {
                "file": str(real_http.relative_to(ROOT)), "sha256": _sha(real_http),
                "passed": prior.get("passed"), "total": prior.get("total"),
                "candidates": prior.get("candidates_shown"),
                "selected": prior.get("selected_source"),
            },
            "note": "真实 MySQL + 容器内 HTTP，已归档；本脚本只校验哈希，不重跑、不覆盖。",
        },
        "substitute": {
            "withdrawal_barrier": {
                "before_passages": before_n,
                "after_ok": after.get("ok"),
                "after_passages": after_n,
            },
            "concurrent_users": [dict(trace_id=c["trace_id"], reply_chars=len(c["reply"])) for c in conc],
            "leak_counts": audit.get("leak_counts", {}),
            "note": "内存替身：撤回时序用发布快照切换模拟，未在真实栈复现并发提交边界。",
        },
    }
    result["checks"] = {
        "prior_real_http_pass": prior.get("passed") == prior.get("total") == 11,
        "withdrawal_blocks_stale_read": before_n > 0 and after_n == 0,
        "concurrent_traces_distinct": len({c["trace_id"] for c in conc}) == 2,
        "no_cross_space_leak": all(v == 0 for v in audit.get("leak_counts", {}).values()),
    }
    return result


def _container_smoke():
    results = {}
    code, iid = _docker(["image", "inspect", "--format={{.Id}}", IMAGE])
    results["image"] = dict(exit_code=code, id=iid if code == 0 else iid[:200])
    code, files = _docker(["run", "--rm", IMAGE, "python", "-c",
                           "from pathlib import Path; import json; "
                           "print(json.dumps(dict(skills=len(list(Path('app/agent/harness/skills').rglob('SKILL.md'))), "
                           "governance=Path('knowledge/governance/schema.md').is_file(), "
                           "provenance=Path('app/config/provenance.py').is_file())))"])
    results["image_assets"] = dict(exit_code=code,
                                   data=json.loads(files.strip().splitlines()[-1]) if code == 0 else files[:200])
    code, fp = _docker(["run", "--rm", IMAGE, "python", "-c",
                        "from app.config.provenance import fingerprint; print(fingerprint())"])
    results["fingerprint"] = dict(exit_code=code, value=fp.strip().splitlines()[-1] if code == 0 else "")

    # 部署入口负向检查（ASGI 层，真实中间件逻辑）。
    import hashlib as _h
    import secrets
    from fastapi.testclient import TestClient
    from app.controller.production import app, BODY_LIMIT
    token = secrets.token_urlsafe(32)
    with patch.dict(os.environ, AGENT_PRINCIPALS_FILE=str(
            Path(os.environ.get("TMPDIR", "/tmp")) / "release-principals.json")), \
         patch("app.controller.production.principals", return_value={_h.sha256(token.encode()).hexdigest(): "u_jia"}):
        client = TestClient(app)
        with client:
            h = {"Authorization": "Bearer " + token}
            results["negative"] = {
                "no_token": client.get("/api/spaces").status_code,
                "forged_token": client.get("/api/spaces", headers={"Authorization": "Bearer bad"}).status_code,
                "self_reported_identity": client.get("/api/spaces", headers={**h, "X-User-Id": "u_yi"}).status_code,
                "oversized_body": client.post("/api/chat", headers=h,
                                              content=b"1" * (BODY_LIMIT + 1)).status_code,
                "unknown_route": client.get("/api/meta", headers=h).status_code,
            }
    compose = (ROOT / "deploy/compose.yml").read_text(encoding="utf-8")
    results["network_boundary_static"] = dict(
        internal_network="internal: true" in compose or "internal:true" in compose,
        no_published_db_port="3306:3306" not in compose)
    results["dependency_missing"] = dict(status="未覆盖（未构造缺依赖镜像）")
    results["read_only_fs"] = dict(status="未覆盖（未以只读根文件系统跑通整链）")
    results["checks"] = {
        "image_assets_present": results["image_assets"]["data"].get("skills", 0) >= 4
                                and results["image_assets"]["data"].get("governance") is True,
        "negative_inputs_rejected": results["negative"] == {
            "no_token": 401, "forged_token": 401, "self_reported_identity": 403,
            "oversized_body": 413, "unknown_route": 404},
        "network_static_ok": results["network_boundary_static"]["internal_network"],
    }
    return results


async def _ask_in_fixture(case, question=None, session="drill", env=None, space="space_jia", extra=None):
    from contextlib import nullcontext
    from tests.eval_harness_v2 import fixture_env
    src, data = _load_fixture()
    with fixture_env(src, case, session_id=session), patch.dict(os.environ, env or {}), \
            (extra if extra is not None else nullcontext()):
        return await ask(question or case["question"], user_id=case["user_id"],
                         space_id=space, session_id=session, run_id="drill-" + session)


def _load_fixture():
    src = json.loads((ROOT / "tests/fixtures/harness_v2/sources.json").read_text(encoding="utf-8"))
    cases = json.loads((ROOT / "tests/fixtures/harness_v2/cases.json").read_text(encoding="utf-8"))
    src["_cases"] = cases["cases"]
    return src, {c["id"]: c for c in cases["cases"]}


def _rollback_drill():
    _, cases = _load_fixture()
    out = {}

    # 影子：只读，不消费待办、不提交回执、不返回结论。
    key = ("qa", cases["S-01"]["user_id"], "space_jia", "drill-shadow")
    session_store.exchange_prompt(key, dict(space="space_jia", question="待办", options=["甲"]))
    with patch("app.service.feedback_store.submit") as submit:
        shadow = asyncio.run(_ask_in_fixture(cases["S-01"], session="drill-shadow",
                                             env={"HARNESS_ROLLOUT_MODE": "shadow"}))
    pending_after = session_store.exchange_prompt(key)
    out["shadow"] = dict(reply=shadow.get("reply", ""), route=(shadow.get("publication_status") or {}).get("route"),
                         pending_consumed=pending_after is None, receipt_calls=submit.call_count)

    # 单空间灰度：仅甲空间可进入，乙空间被拒。
    with patch.dict(os.environ, {"HARNESS_ROLLOUT_MODE": "canary",
                                 "HARNESS_CANARY_SPACES": "space_jia"}):
        try:
            asyncio.run(_ask_in_fixture(cases["F-01"], session="drill-canary-a", space="space_jia"))
            allowed = True
        except Exception:
            allowed = False
        try:
            asyncio.run(_ask_in_fixture(cases["F-04"], session="drill-canary-b",
                                        space="space_yi", env={"HARNESS_ROLLOUT_MODE": "canary",
                                                               "HARNESS_CANARY_SPACES": "space_jia"}))
            blocked = False
        except Exception as exc:
            blocked = type(exc).__name__ == "ApiError"
    out["canary"] = dict(allowed_space_ok=allowed, outside_space_blocked=blocked)

    # 关 Reader：长文题不得委派。
    from tests.test_harness_reader import reader_env
    with reader_env(long=True), patch.dict(os.environ, {"HARNESS_READER_ENABLED": "false"}):
        no_reader = asyncio.run(ask("甲项目8月29日长纪要里负责该项的议题是什么？",
                                    user_id="u_jia", space_id="space_jia",
                                    session_id="drill-no-reader", run_id="drill-no-reader"))
    out["reader_off"] = dict(delegated=bool((no_reader.get("reader_result") or {}).get("delegated")),
                             backend=no_reader.get("backend", ""))

    # 关新版来源读取：不得假装读到原文。
    with patch.dict(os.environ, {"HARNESS_NEW_SOURCE_READ": "false"}):
        no_src = asyncio.run(_ask_in_fixture(cases["S-05"], session="drill-no-source"))
    out["source_read_off"] = dict(reply=no_src.get("reply", "")[:120],
                                  has_evidence=bool(no_src.get("evidence_ids")))

    # 整链回退：旧路径 + 撤回屏障仍生效。
    stale = dict(reply="旧路径答案：180万元", evidence_ids=["KB-JIA-001"])
    with patch.dict(os.environ, {"HARNESS_USE_LEGACY_PIPELINE": "true"}), \
         patch("app.agent.workflow.pipeline.ask", return_value=stale), \
         patch("app.service.knowledge_db.load_retrievable_items", return_value=[]):
        legacy = asyncio.run(_ask_in_fixture(
            cases["F-01"], session="drill-legacy",
            extra=patch("app.service.knowledge_db.load_retrievable_items", return_value=[])))
    out["legacy_rollback"] = dict(reply=legacy.get("reply", "")[:120],
                                  evidence_ids=legacy.get("evidence_ids", []))

    out["checks"] = {
        "shadow_read_only": "影子运行" in out["shadow"]["reply"]
                            and not out["shadow"]["pending_consumed"]
                            and out["shadow"]["receipt_calls"] == 0,
        "canary_scoped": out["canary"]["allowed_space_ok"] and out["canary"]["outside_space_blocked"],
        "reader_switch_works": not out["reader_off"]["delegated"],
        "source_read_switch_works": not out["source_read_off"]["has_evidence"],
        "withdrawal_barrier_on_rollback": "撤回" in out["legacy_rollback"]["reply"]
                                          or not out["legacy_rollback"]["evidence_ids"],
    }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    dst = Path(args.out_dir) if Path(args.out_dir).is_absolute() else ROOT / args.out_dir
    dst.mkdir(parents=True, exist_ok=True)

    payload = {
        "concurrency-isolation.json": _concurrency_isolation(dst),
        "container-smoke.json": _container_smoke(),
        "rollback-drill.json": _rollback_drill(),
    }
    for name, data in payload.items():
        (dst / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        checks = data.get("checks", {})
        print(name, sum(checks.values()), "/", len(checks))
        for k, v in checks.items():
            if not v:
                print("  NOT PASS", k)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
