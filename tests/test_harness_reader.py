"""E 专项：Reader 跨页补读、权限与预算、缺项与停止证据。

长纪要三页：第1页"由孙八负责该项"（缺对象），第2页才是议题，第3页是未激活草案
（含无业务含义标记 ISO-DRAFT，不得进正式上下文）。短文对照不得启动 Reader。
"""
from __future__ import annotations

import json
import sys
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.support.wiki_release import manifest

SID = "SRC-READER-LONG"
MARK_DRAFT = "ISO-DRAFT-9Z"
PAGES = [
    "长纪要第1页。会议发生日：2026-08-29。事项由孙八负责该项。",
    "长纪要第2页。议题：设备排期；决定分两批验收，由陈安跟进。",
    f"长纪要第3页。草案：预算上调至999万元。{MARK_DRAFT}（未生效）",
]
SLICES = [
    dict(id="KB-RD-001", title="负责人", type="progress", content=PAGES[0],
         active=True, start=0, end=len(PAGES[0])),
    dict(id="KB-RD-002", title="议题", type="rule", content=PAGES[1],
         active=True, start=len(PAGES[0]), end=len(PAGES[0]) + len(PAGES[1])),
    dict(id="KB-RD-003", title="草案", type="rule", content=PAGES[2],
         active=False, start=len(PAGES[0]) + len(PAGES[1]),
         end=sum(len(x) for x in PAGES)),
]
# 锚点必须逐字命中整篇原文
FULL = "".join(PAGES)
for i, sl in enumerate(SLICES):
    sl["start"] = FULL.find(sl["content"])
    sl["end"] = sl["start"] + len(sl["content"])

SHORT = "短纪要。会议发生日：2026-08-29。议题：结算周期为季结。由张三负责。"
SHORT_SLICE = dict(id="KB-RD-S01", title="结算", type="rule", content=SHORT,
                   active=True, start=0, end=len(SHORT))


@contextmanager
def reader_env(*, long=True):
    sources = [dict(source_id=SID, name="长纪要", source_type="meeting_note",
                    generated_at="2026-08-30T00:00:00", content=FULL, slices=SLICES)] if long else [
        dict(source_id="SRC-READER-SHORT", name="短会议纪要", source_type="meeting_note",
             generated_at="2026-08-30T00:00:00", content=SHORT, slices=[SHORT_SLICE])]
    rows = []
    for s in sources:
        for sl in s["slices"]:
            rows.append(dict(id=sl["id"], topic=sl["title"], content=sl["content"],
                             active=int(sl["active"]), source_id=s["source_id"],
                             source=s["name"], source_type=s["source_type"],
                             generated_at=s["generated_at"], project="proj_jia",
                             space_id="space_jia", start=sl["start"], end=sl["end"],
                             full_text=s["content"]))

    def projects_of(u): return {"proj_jia": "owner"}
    def spaces_of(u): return [dict(space_id="space_jia", project_id="proj_jia",
                                   name="甲项目", space_type="project", role="owner")]
    def get_space(sp): return dict(space_id=sp, project_id="proj_jia", name=sp)
    def visible(user, sp):
        from app.service.member_service import ApiError
        if user != "u_jia" or sp != "space_jia": raise ApiError(403, "无权")
        return True
    def published(u, sp):
        return manifest([r for r in rows if r["active"]], sp)

    def fake_query(sql, params=()):
        q = " ".join(sql.split())
        if "FROM knowledge_contents k JOIN source_documents d" in q:
            sid = params[0] if params else ""
            return [dict(r) for r in rows if r["source_id"] == sid]
        if "FROM source_documents d JOIN knowledge_contents k" in q:
            out, seen = [], set()
            for s in sources:
                if s["source_id"] not in seen:
                    seen.add(s["source_id"])
                    out.append(dict(source_id=s["source_id"], name=s["name"],
                                    source_type=s["source_type"], generated_at=s["generated_at"]))
            return out
        return []

    patches = [
        patch("app.service.member_service.projects_of_user", side_effect=projects_of),
        patch("app.service.space_service.list_spaces_for_user", side_effect=spaces_of),
        patch("app.service.space_service.get_space", side_effect=get_space),
        patch("app.service.wiki_explore._visible_space", side_effect=visible),
        patch("app.service.compiled_wiki.published", side_effect=published),
        patch("app.service.wiki_release_store.denied", return_value=set()),
        patch("app.service.wiki_release_store.deleted", return_value=set()),
        patch("app.store.mysql_client.query", side_effect=fake_query),
        patch("app.agent.workflow.triage._known_projects_mysql",
              return_value=[("proj_jia", "甲项目")]),
        patch("app.service.knowledge_db.load_retrievable_items", return_value=[]),
    ]
    from contextlib import ExitStack
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield


def _run(question):
    import asyncio
    from app.agent.harness.control import run_harness
    return asyncio.run(run_harness("reader-e2e", question, user_id="u_jia",
                                   space_id="space_jia", scope_project="proj_jia",
                                   as_of_date=date.today().isoformat()))


class ReaderTest(unittest.TestCase):
    def test_long_minute_cross_page_read_with_budget(self):
        with reader_env(long=True):
            state = _run("甲项目8月29日长纪要里，由孙八负责该项的议题是什么？")
        result = state.get("reader_result") or {}
        trace = state.get("reader_trace") or []
        self.assertTrue(result.get("delegated"), state.get("reply"))
        self.assertLessEqual(result.get("steps", 0), 3, result)
        # 页序：第一页先读 KB-RD-001，补读才出现 KB-RD-002；草案不得出现。
        consumed = result.get("consumed") or []
        self.assertEqual(consumed[:2], ["KB-RD-001", "KB-RD-002"], consumed)
        self.assertNotIn("KB-RD-003", consumed, consumed)
        self.assertTrue(trace and any(t.get("need_more") for t in trace), trace)
        self.assertTrue(result.get("stop_reason"), result)
        ids = [e["id"] for e in state.get("evidence", [])]
        self.assertNotIn("KB-RD-003", ids, ids)
        blob = json.dumps(state, ensure_ascii=False, default=str)
        self.assertNotIn(MARK_DRAFT, blob)
        self.assertIn("设备排期", state.get("reply", ""))

    def test_short_minute_never_delegates(self):
        with reader_env(long=False):
            state = _run("8月29日短会议纪要里结算周期怎么写的？")
        self.assertFalse((state.get("reader_result") or {}).get("delegated", False))
        self.assertIn("季结", state.get("reply", ""))

    def test_no_dangling_reference_stops_immediately(self):
        with reader_env(long=True):
            state = _run("甲项目8月29日会议纪要的议题是什么？")
        result = state.get("reader_result") or {}
        self.assertFalse(result.get("delegated", False), result)
        self.assertFalse(state.get("reader_trace"), state.get("reader_trace"))


if __name__ == "__main__":
    unittest.main()
