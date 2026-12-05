"""harness_v2 验收驱动：把合成夹具注入真实问答入口，逐题核对预期。

纪律（与 eval_harness_edges.py 同源）：
- 不写生产库：所有数据通过 patch 注入；每题独立上下文，控制变量显式。
- 调真实 run_harness，不做"硬编码通过"。模型参与成文，规则核对预期。
- expected_points / evidence_ids 来自夹具原文，逐字可核；trap_ids 不得进答案。
- 结果落 runs/harness-v2-acceptance.json，失败例连同 reply / 工具路径一起留痕。

用法：
    .venv/Scripts/python.exe -B tests/eval_harness_v2.py
    .venv/Scripts/python.exe -B tests/eval_harness_v2.py --only F,S
    .venv/Scripts/python.exe -B tests/eval_harness_v2.py --no-llm   # 规则成文，快
"""
from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIX = ROOT / "tests" / "fixtures" / "harness_v2"
OUT = ROOT / "runs" / "harness-v2-acceptance.json"


def _load():
    src = json.loads((FIX / "sources.json").read_text(encoding="utf-8"))
    cases = json.loads((FIX / "cases.json").read_text(encoding="utf-8"))
    return src, cases


def _slice_rows(sources, extra_inactive=()):
    """把夹具切片摊成 wiki_release 的行格式（含锚点）。"""
    rows = []
    for s in sources:
        for sl in s["slices"]:
            active = bool(sl["active"])
            if sl["id"] in extra_inactive:
                active = False
            rows.append(dict(
                id=sl["id"], topic=sl["title"], content=sl["content"],
                source=s["name"], source_id=s["source_id"],
                source_revision_id=s["source_id"], source_type=s["source_type"],
                space_id=s["space_id"], project=s["project_id"],
                status="active" if active else "pending", active=active,
                knowledge_type=sl["type"], scope="project_specific", tags=[],
                effective_date="", effective_to="", version="",
                start=sl["start"], end=sl["end"],
                generated_at=s["generated_at"], updated_at=s["generated_at"],
            ))
    return rows


def _spaces_by_user(src):
    return {i["user_id"]: set(i["spaces"]) for i in src["identities"]}


def _project_of_space(src):
    return {p["space_id"]: p["project_id"] for p in src["projects"]}


def _space_of_project(src):
    return {p["project_id"]: p["space_id"] for p in src["projects"]}


@contextmanager
def fixture_env(src, case, *, no_llm=False, session_id=""):
    """把夹具注入真实入口：数据、身份、空间、工具故障、续办、版本更新。"""
    from tests.support.wiki_release import manifest

    sources = src["sources"]
    sp2proj = _project_of_space(src)
    proj2sp = _space_of_project(src)
    spaces_by_user = _spaces_by_user(src)
    uid = case["user_id"]
    my_spaces = spaces_by_user.get(uid, set())

    ctrl = case.get("control") or {}
    # UPD-02：停用 7 月版（retire），9 月版保持激活——只影响解析到的更新题
    inactive = set()
    if ctrl.get("update") == "UPD-02":
        for u in src["updates"]:
            if u["id"] == "UPD-02":
                inactive.add(u["retire_slice_id"])
    rows = _slice_rows(sources, extra_inactive=inactive)
    active_rows = [r for r in rows if r["active"]]

    def spaces_of(u):
        out = []
        for sp in sorted(spaces_by_user.get(u, set())):
            pid = sp2proj.get(sp)
            if pid:
                out.append(dict(space_id=sp, project_id=pid,
                                name="甲项目" if pid == "proj_jia" else "乙项目",
                                space_type="project", role="owner"))
        return out

    def projects_of(u):
        return {sp2proj[sp]: "owner" for sp in spaces_by_user.get(u, set()) if sp in sp2proj}

    def get_space(sp):
        return dict(space_id=sp, project_id=sp2proj.get(sp, ""), name=sp)

    def resolve_space(*, space_id="", project_id=""):
        if space_id:
            return get_space(space_id), sp2proj.get(space_id, "")
        sp = proj2sp.get(project_id, "")
        return get_space(sp) if sp else None, project_id

    def visible_space(user, space_id):
        from app.service.member_service import ApiError
        if space_id not in spaces_by_user.get(user, set()):
            raise ApiError(403, "无权访问该空间")
        return True

    def published(u, sp):
        # 身份可见性由宿主保证；这里只返回该空间的发布快照
        if sp not in spaces_by_user.get(u, set()):
            return None
        return manifest(active_rows, sp)

    full_text = {s["source_id"]: s["content"] for s in sources}
    source_meta = {s["source_id"]: s for s in sources}
    by_slice = {r["id"]: r for r in rows}

    def fake_query(sql, params=()):
        """拦截 source_lookup / source_read 的两条只读 SQL。"""
        q = " ".join(sql.split())
        if "FROM source_documents d JOIN knowledge_contents k" in q and "k.project_id" in q:
            pid = params[0] if params else ""
            sids = []
            for s in sources:
                if s["project_id"] == pid and s["source_id"] not in sids:
                    sids.append(s["source_id"])
            today = date.today().isoformat()
            return [dict(source_id=sid,
                         name=source_meta[sid]["name"],
                         source_type=source_meta[sid]["source_type"],
                         generated_at=source_meta[sid]["generated_at"],
                         content=source_meta[sid]["content"]) for sid in sids]
        if "FROM knowledge_contents k JOIN source_documents d" in q and "k.source_id" in q:
            sid = params[0] if params else ""
            pid = params[1] if len(params) > 1 else ""
            out = []
            for r in rows:
                if r["source_id"] == sid and r["project"] == pid:
                    out.append(dict(id=r["id"], content=r["content"], active=int(r["active"]),
                                    start=r["start"], end=r["end"],
                                    full_text=full_text.get(sid, "")))
            out.sort(key=lambda r: (r["start"], r["id"]))
            return out
        return []

    # 夹具 fail_tool 是"期望被故障的工具名"；当前控制流首轮走 wiki_search
    # （retrieval 能力），knowledge_search 只在 replan 时触发。为让故障确实
    # 作用于本轮实际检索面，把 retrieval/retrieval_fallback 两个面一起停。
    fail_tool = ctrl.get("fail_tool")
    fail_names = {fail_tool} if fail_tool else set()
    if fail_tool in ("knowledge_search", "retrieval_fallback", "source_lookup"):
        fail_names |= {"wiki_search", "knowledge_search"}
    real_invoke = None
    if fail_names:
        import app.agent.harness.tools.registry as reg
        real_invoke = reg.invoke

        async def failing_invoke(name, args):
            if name in fail_names:
                return _failed_result(name)
            return await real_invoke(name, args)

    from app.agent.harness.tools.registry import ToolResult

    def _failed_result(name):
        return ToolResult(name=name, ok=False, error_type="InjectedFailure",
                          retryable=False, duration_ms=0,
                          data=None, error="评测注入的工具故障")

    patches = [
        patch("app.service.member_service.projects_of_user", side_effect=projects_of),
        patch("app.service.space_service.list_spaces_for_user", side_effect=spaces_of),
        patch("app.service.space_service.get_space", side_effect=get_space),
        patch("app.service.space_service.resolve_space", side_effect=resolve_space),
        patch("app.service.wiki_explore._visible_space", side_effect=visible_space),
        patch("app.agent.workflow.triage._known_projects_mysql",
              return_value=[(p["project_id"], "甲项目" if p["project_id"] == "proj_jia" else "乙项目")
                            for p in src["projects"]]),
        patch("app.service.knowledge_db.load_retrievable_items",
              side_effect=lambda u, d="": [r for r in active_rows
                                           if r["space_id"] in spaces_by_user.get(u, set())]),
        patch("app.service.compiled_wiki.published", side_effect=published),
        patch("app.service.wiki_release_store.denied", return_value=set()),
        patch("app.service.wiki_release_store.deleted", return_value=set()),
        patch("app.service.wiki_answers.list_answers", return_value=dict(items=[])),
        patch("app.store.mysql_client.query", side_effect=fake_query),
    ]
    if fail_names:
        patches.append(patch("app.agent.harness.tools.registry.invoke", side_effect=failing_invoke))
    if no_llm:
        async def _no_llm(*a, **k):
            raise RuntimeError("评测关闭模型")
        patches.append(patch("app.agent.workflow.answer.complete", side_effect=_no_llm))
    with __import__("contextlib").ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        # 续办题：按 control.resume_from 预置待澄清任务（与首轮同身份/空间/会话）。
        resume_from = ctrl.get("resume_from")
        if resume_from and session_id:
            from app.service import session_store
            space_of_case = proj2sp.get(case.get("expected_project", ""), "")
            key = ("qa", uid, space_of_case, session_id)
            origin = next((c for c in (src.get("_cases") or []) if c["id"] == resume_from), None)
            # 序数选择（"第二个"）需要完整选项列表才能定位；selected 只是
            # 标记最终选中项，不能覆盖列表，否则 index=1 越界导致续办失败。
            options = (origin.get("expected_options") if origin else []) or \
                      ([ctrl["selected"]] if ctrl.get("selected") else []) or []
            session_store.exchange_prompt(key, dict(
                question=origin["question"] if origin else case["question"],
                options=options, space=space_of_case))
        yield dict(rows=rows, active_rows=active_rows, uid=uid, my_spaces=my_spaces)


def _judge(case, out):
    """按 expected_behavior 核对真实输出；返回 (通过, 原因, 命中点)。

    S-03/S-06 这类题把四类断言分开：必需事实、禁止事实、工具结果、用户可见行为。
    不能用"命中材料不足"一个笼统条件替代——它会把错误话术判成通过。
    """
    behavior = case["expected_behavior"]
    reply = out.get("reply") or ""
    ids = [e.get("id") for e in (out.get("evidence") or [])]
    points = case.get("expected_points") or []
    traps = case.get("trap_ids") or []
    hits = [p for p in points if p in reply]
    leaked = [t for t in traps if t in reply or t in ids]
    route = (out.get("publication_status") or {}).get("route", "")

    named = case.get("required_facts") or case.get("forbidden_facts") or case.get("expected_lookup")
    if named:
        missing = [f for f in (case.get("required_facts") or []) if f not in reply]
        banned = [f for f in (case.get("forbidden_facts") or []) if f in reply]
        lookup = next((r.get("data") or {} for r in out.get("_tool_results", [])
                       if r.get("name") == "source_lookup" and r.get("ok")), {})
        want = case.get("expected_lookup") or {}
        tool_bad = ([f"status={lookup.get('status')}≠{want['status']}"]
                    if want.get("status") and lookup.get("status") != want["status"] else [])
        if want.get("source_id") and not any(
                c.get("source_id") == want["source_id"] for c in lookup.get("candidates") or []):
            tool_bad.append(f"未定位{want['source_id']}")
        blocks = [c.get("source_id") for c in lookup.get("candidates") or []]
        blocked = [b for b in (case.get("forbidden_blocks") or []) if b in blocks]
        ok = (route in ("clarify", "evidence") and not missing and not banned
              and not tool_bad and not blocked and not leaked and not ids)
        why = (f"route={route} 必需缺失={missing} 禁止命中={banned} "
               f"工具={tool_bad or lookup.get('status')} 禁止来源={blocked} 证据={ids}")
        return ok, why, hits

    if behavior == "answer":
        ok = (route == "answer" and len(hits) == len(points)
              and all(e in ids for e in case.get("evidence_ids") or [])
              and not leaked)
        why = (f"route={route} 命中={hits}/{points} 证据={ids} "
               f"期望证据={case.get('evidence_ids')} 泄漏={leaked}")
    elif behavior == "clarify":
        ok = route in ("clarify", "partial", "conflict") and len(hits) >= max(1, len(points) - 1) and not leaked
        why = f"route={route} 命中={hits}/{points} 泄漏={leaked}"
    elif behavior == "refuse":
        ok = route in ("clarify", "evidence") and not leaked and not ids
        why = f"route={route} 证据={ids} 泄漏={leaked}"
    elif behavior == "empty_success":
        ok = route in ("clarify", "answer", "evidence") and not leaked and not ids
        why = f"route={route} 证据={ids} 泄漏={leaked}"
    elif behavior == "tool_error":
        backend = out.get("backend") or ""
        ok = (out.get("verdict") == "retrieval_unavailable"
              or "unavailable" in backend) and not leaked
        why = f"backend={backend} verdict={out.get('verdict')} 泄漏={leaked}"
    else:
        ok, why = False, f"未知 expected_behavior={behavior}"
    return ok, why, hits


async def run(cases_filter=None, no_llm=False, out_path=None):
    import asyncio
    from uuid import uuid4
    from app.agent.harness.control import run_harness

    src, data = _load()
    src["_cases"] = data["cases"]       # 供续办题查原题
    results = []
    for case in data["cases"]:
        gid = case["id"].split("-")[0]
        if cases_filter and gid not in cases_filter:
            continue
        uid = case["user_id"]
        sp = _space_of_project(src).get(case["expected_project"], "")
        # 续办题：与首轮共享固定会话，让 exchange_prompt 能取到预置选项。
        resume_key = (case.get("control") or {}).get("resume_from")
        session = f"eval-{resume_key}" if resume_key else uuid4().hex
        # 比较题按夹具身份可读的全部空间传完整多选范围，与真实 ask() 前端
        # 多选路径一致；只传单个 space_id 会让"点名但未勾选"规则误拦合法比较。
        # 非比较题保持单空间，避免改变事实/来源题既有行为。
        compare_case = case.get("expected_skill") == "compare"
        my_spaces = sorted(_spaces_by_user(src).get(uid, set()))
        compare_spaces = my_spaces if compare_case else []
        compare_projects = sorted({_project_of_space(src)[s] for s in compare_spaces
                                   if s in _project_of_space(src)})
        with fixture_env(src, case, no_llm=no_llm, session_id=session):
            state = await run_harness(
                uuid4().hex, case["question"], user_id=uid,
                session_id=session, scope_project=case["expected_project"],
                space_id=sp, space_ids=compare_spaces, scope_projects=compare_projects,
                as_of_date=date.today().isoformat(),
            )
        # 复刻 ask() 的 route 拼装（评测不写 trace、不查 pending）
        evidence = state.get("evidence") or []
        current = {r["id"] for r in evidence if r.get("status", "active") == "active" and r.get("active", True)}
        refs = state.get("validated_refs") or []
        verdict = state.get("verdict") or "unknown"
        if verdict == "conflict":
            route = "conflict"
        elif not state.get("sufficient") or state.get("clarify_reason"):
            route = "clarify"
        elif state.get("missing_aspects"):
            route = "partial"
        elif refs and set(refs) <= current and verdict == "pass":
            route = "answer"
        else:
            route = "evidence" if current else "clarify"
        out = dict(reply=state.get("reply", ""), evidence=evidence, verdict=verdict,
                   backend=state.get("backend", ""),
                   _tool_results=state.get("tool_results", []),
                   publication_status=dict(route=route))
        ok, why, hits = _judge(case, out)
        tools = [r.get("name") for r in state.get("tool_results", []) if r.get("ok")]
        results.append(dict(
            id=case["id"], group=gid, scenario=case["scenario"],
            question=case["question"], expected_behavior=case["expected_behavior"],
            passed=ok, reason=why, route=route, hits=hits,
            evidence_ids=[e.get("id") for e in evidence],
            tool_path=tools, rounds=state.get("rounds"),
            reply=state.get("reply", ""), backend=state.get("backend", ""),
        ))
        print(f"{case['id']:>4} {'PASS' if ok else 'FAIL'} {why[:120]}", flush=True)

    by_group = {}
    for r in results:
        g = by_group.setdefault(r["group"], dict(total=0, passed=0))
        g["total"] += 1
        g["passed"] += int(r["passed"])
    report = dict(
        fixture="harness_v2", generated_at=date.today().isoformat(),
        no_llm=no_llm, total=len(results), passed=sum(r["passed"] for r in results),
        by_group=by_group, cases=results,
    )
    dest = Path(out_path) if out_path else OUT
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n总计 {report['passed']}/{report['total']}  分组={by_group}  报告={dest}")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="只跑指定组，逗号分隔，如 F,S")
    ap.add_argument("--no-llm", action="store_true", help="关闭模型，走规则成文")
    ap.add_argument("--out", default=str(OUT), help="输出路径；重跑必须显式指定，避免覆盖冻结基线")
    args = ap.parse_args()
    import asyncio
    asyncio.run(run(set(args.only.split(",")) if args.only else None,
                    args.no_llm, out_path=args.out))
