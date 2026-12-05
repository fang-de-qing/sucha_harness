"""A 专项：读到一个获准切片 ≠ 获准读取整篇。

先提交本测试（修复前应失败），再改 source.py。纪律：
- 同一来源顺序放 有效A / 未激活B / 有效C / 已删除D，每段一个无业务含义的唯一标记；
- B、D 的标记不得进入正式工具返回、模型输入、轨迹载荷或正式答复；
- 定位阶段不得用不可见切片正文生成候选日期；
- 身份与空间由宿主认证上下文绑定，不信任工具参数；
- 报告只记命中计数，不把敏感标记正文写进日志。
"""
from __future__ import annotations

import json
import sys
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.service.member_service import ApiError
from tests.support.wiki_release import manifest

MARK_A, MARK_B, MARK_C, MARK_D = ("ISO-A7X", "ISO-B2Y", "ISO-C9Z", "ISO-D4W")
MARK_YI = "ISO-YI5Q"
TEXT = (
    "隔离来源核验\n"
    "会议发生日：2026-08-29。文档生成日：2026-09-01。\n"
    f"段落A {MARK_A} 该段发生在8月29日。\n"
    f"段落B {MARK_B} 该段发生在9月9日。\n"
    f"段落C {MARK_C} 该段发生在8月29日。\n"
    f"段落D {MARK_D} 该段发生在10月10日。"
)
YI_TEXT = (
    "乙项目同日会议\n"
    f"会议发生日：2026-08-29。{MARK_YI}\n"
    "议题：乙项目隔离事项。"
)
SID, SID_YI = "SRC-ISO-JIA", "SRC-ISO-YI"
DELETED = {"KB-ISO-004"}


def _row(bid, content, active, sid=SID, project="proj_jia", space="space_jia"):
    return dict(id=bid, topic=bid, content=content, active=active,
                source_id=sid, source=sid, source_type="meeting_minutes",
                generated_at="2026-09-01T00:00:00", project=project,
                space_id=space, start=TEXT.find(content) if sid == SID else YI_TEXT.find(content),
                end=TEXT.find(content) + len(content) if sid == SID else YI_TEXT.find(content) + len(content),
                full_text=TEXT if sid == SID else YI_TEXT)


A_ROWS = [
    _row("KB-ISO-001", f"段落A {MARK_A} 该段发生在8月29日。", 1),
    _row("KB-ISO-002", f"段落B {MARK_B} 该段发生在9月9日。", 0),
    _row("KB-ISO-003", f"段落C {MARK_C} 该段发生在8月29日。", 1),
    _row("KB-ISO-004", f"段落D {MARK_D} 该段发生在10月10日。", 1),
]
YI_ROWS = [_row("KB-ISO-Y01", YI_TEXT.splitlines()[1], 1, SID_YI, "proj_yi", "space_yi")]
ALL_ROWS = A_ROWS + YI_ROWS
SECRETS = [MARK_B, MARK_D, MARK_YI]


@contextmanager
def iso_env(*, uid="u_jia", space="space_jia", denied=(), deleted=(), bound=True):
    """替身环境：身份/空间/发布快照/删除撤回/查询，全部在内存。"""
    denied, deleted = set(denied), set(deleted)

    def projects_of(u):
        return {"proj_jia": "owner"} if u == "u_jia" else {"proj_yi": "owner"}

    def spaces_of(u):
        return [dict(space_id="space_jia", project_id="proj_jia", name="甲项目",
                     space_type="project", role="owner")] if u == "u_jia" else [
               dict(space_id="space_yi", project_id="proj_yi", name="乙项目",
                    space_type="project", role="owner")]

    def get_space(sp):
        return dict(space_id=sp, project_id="proj_jia" if sp == "space_jia" else "proj_yi", name=sp)

    def visible(user, sp):
        if not user:
            raise ApiError(401, "需要身份")
        if sp not in {s["space_id"] for s in spaces_of(user)}:
            raise ApiError(403, "无权阅读该空间")
        return True

    def published(u, sp):
        if sp not in {s["space_id"] for s in spaces_of(u)}:
            return None
        rows = [r for r in ALL_ROWS if r["space_id"] == sp and r["active"]]
        book = manifest(rows, sp)
        book["records"] = {k: v for k, v in book["records"].items()
                           if v["source_id"] not in denied and k not in deleted}
        return book

    def fake_query(sql, params=()):
        q = " ".join(sql.split())
        if "FROM knowledge_contents k JOIN source_documents d" in q:
            sid = params[0] if params else ""
            pid = params[1] if len(params) > 1 else ""
            return [dict(r) for r in ALL_ROWS if r["source_id"] == sid and r["project"] == pid]
        if "FROM source_documents d JOIN knowledge_contents k" in q:
            pid = params[0] if params else ""
            out, seen = [], set()
            for r in ALL_ROWS:
                if r["project"] == pid and r["source_id"] not in seen:
                    seen.add(r["source_id"])
                    out.append(dict(source_id=r["source_id"], name=r["source"],
                                    source_type=r["source_type"], generated_at=r["generated_at"],
                                    content=r["full_text"]))
            return out
        return []

    patches = [
        patch("app.service.member_service.projects_of_user", side_effect=projects_of),
        patch("app.service.space_service.list_spaces_for_user", side_effect=spaces_of),
        patch("app.service.space_service.get_space", side_effect=get_space),
        patch("app.service.space_service.resolve_space",
              side_effect=lambda **kw: (get_space(kw.get("space_id", "space_jia")),
                                        "proj_jia" if kw.get("space_id", "space_jia") == "space_jia" else "proj_yi")),
        patch("app.service.wiki_explore._visible_space", side_effect=visible),
        patch("app.service.compiled_wiki.published", side_effect=published),
        patch("app.service.wiki_release_store.denied", return_value=denied),
        patch("app.service.wiki_release_store.deleted", return_value=deleted),
        patch("app.service.wiki_answers.list_answers", return_value=dict(items=[])),
        patch("app.store.mysql_client.query", side_effect=fake_query),
        patch("app.agent.workflow.triage._known_projects_mysql",
              return_value=[("proj_jia", "甲项目"), ("proj_yi", "乙项目")]),
        patch("app.service.knowledge_db.load_retrievable_items", return_value=[]),
    ]
    with __import__("contextlib").ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        if bound:
            from app.agent.harness.tools.identity import bind_identity
            with bind_identity(uid, space):
                yield
        else:
            yield


class SourceIsolation(unittest.TestCase):
    report = []

    def _lookup(self, **kw):
        from app.agent.harness.tools.source import SourceLookupArgs, source_lookup_handler
        args = dict(viewer_id="u_jia", space_id="space_jia", event_month_day="8月29日", top_k=20)
        args.update(kw)
        return source_lookup_handler(SourceLookupArgs(**args))

    def _read(self, **kw):
        from app.agent.harness.tools.source import SourceReadArgs, source_read_handler
        args = dict(viewer_id="u_jia", space_id="space_jia", source_id=SID,
                    block_ids=[], page_size=20)
        args.update(kw)
        return source_read_handler(SourceReadArgs(**args))

    def _no_secret(self, obj, label):
        blob = json.dumps(obj, ensure_ascii=False, default=str)
        hits = {m: blob.count(m) for m in SECRETS if m in blob}
        self.report.append(dict(check=label, hits=len(hits)))
        self.assertFalse(hits, f"{label} 泄漏受限标记: {sorted(hits)}")
        return blob

    def test_lookup_never_uses_invisible_slice_text_for_dates(self):
        """B(未激活)的9月9日、D(已删除)的10月10日都不生成候选日期。"""
        with iso_env(deleted=DELETED):
            day9 = self._lookup(event_month_day="9月9日")
            day10 = self._lookup(event_month_day="10月10日")
            day29 = self._lookup(event_month_day="8月29日")
        self.assertEqual(day9["status"], "insufficient", day9)
        self.assertEqual(day10["status"], "insufficient", day10)
        self.assertTrue(any(c["source_id"] == SID for c in day29["candidates"]), day29)
        self._no_secret(day29, "lookup_candidates")

    def test_read_returns_only_authorized_passages_without_full_context(self):
        """A、C 可读；B、D 不可读；不再下发 before/after 整篇上下文。"""
        with iso_env(deleted=DELETED):
            got = self._read(block_ids=["KB-ISO-001", "KB-ISO-002", "KB-ISO-003", "KB-ISO-004"])
        self._no_secret(got, "read_passages")
        ids = [p["block_id"] for p in got["passages"]]
        self.assertEqual(ids, ["KB-ISO-001", "KB-ISO-003"], ids)
        self.assertFalse(any("before" in p or "after" in p for p in got["passages"]),
                         "正式取证不得携带整篇前后文")
        self.assertEqual({s["block_id"] for s in got["skipped"]}, {"KB-ISO-002", "KB-ISO-004"})

    def test_unauthorized_source_title_and_date_not_candidate(self):
        """同日乙项目来源对 u_jia 不可见，标题/标记/日期不得成为候选。"""
        with iso_env(deleted=DELETED):
            got = self._lookup(event_month_day="8月29日", source_name="乙项目同日会议")
        self._no_secret(got, "unauthorized_candidate")
        self.assertFalse(any(c["source_id"] == SID_YI for c in got["candidates"]), got)

    def test_identity_is_bound_by_host_not_trusted_from_args(self):
        """参数里的身份/空间不能覆盖宿主认证上下文；未绑定则拒绝回读。"""
        with iso_env(uid="u_jia", space="space_jia", deleted=DELETED):
            got = self._lookup(viewer_id="u_jia", space_id="space_yi", source_id=SID_YI)
        self.assertFalse(any(c["source_id"] == SID_YI for c in got["candidates"]), got)
        with iso_env(bound=False):
            with self.assertRaises(ApiError):
                self._read()

    def test_revocation_takes_effect_mid_session(self):
        """会话中途撤回来源，下一次取页必须重新核验，不能复用上次结果。"""
        with iso_env(deleted=DELETED):
            first = self._read(block_ids=["KB-ISO-001"])
            self.assertTrue(first["passages"])
        with iso_env(deleted=DELETED, denied={SID}):
            second = self._read(block_ids=["KB-ISO-001"])
        self.assertFalse(second["ok"], second)
        self.assertEqual(second["passages"], [])

    def test_no_leak_into_model_input_and_final_state(self):
        """端到端：受限标记不得进入模型输入、成文答复或轨迹载荷（state）。"""
        import asyncio
        captured = {}

        async def fake_complete(system, payload):
            captured["system"] = system
            captured["payload"] = payload
            return json.dumps({"类型": "回答", "正文": "已定位到隔离来源的获准片段。",
                               "证据ID": ["KB-ISO-001", "KB-ISO-003"], "answered": True},
                              ensure_ascii=False)

        with iso_env(deleted=DELETED), patch("app.agent.workflow.answer.complete",
                                              side_effect=fake_complete):
            from app.agent.harness.control import run_harness
            state = asyncio.run(run_harness(
                "iso-e2e", "甲项目8月29日的隔离来源原文怎么写的？",
                user_id="u_jia", space_id="space_jia",
                scope_project="proj_jia", as_of_date=date.today().isoformat()))
        self.assertTrue(captured.get("payload"), "模型输入未被捕获")
        self._no_secret(captured["payload"], "model_input")
        self._no_secret(state.get("reply", ""), "final_answer")
        self._no_secret(state.get("evidence", []), "trace_evidence")
        self._no_secret(state.get("tool_results", []), "trace_tool_results")
        ids = [e["id"] for e in state.get("evidence", [])]
        self.assertIn("KB-ISO-001", ids)
        self.assertIn("KB-ISO-003", ids)
        self.assertFalse({"KB-ISO-002", "KB-ISO-004"} & set(ids), ids)

    @classmethod
    def tearDownClass(cls):
        out = ROOT / "runs" / "handoff-20261204-2154" / "01-source-isolation-counts.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(dict(note="只记命中计数，不记录受限标记正文", checks=cls.report),
                                  ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
