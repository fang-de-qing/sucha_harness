"""B 专项：先判有几场，再决定展示几条。

纪律：
- 身份/来源类型/编号/名称/日期约束合并后先按来源去重判唯一性，再分页；
- top_k 是显示上限，不是"唯一"证据；查到第二个不同来源即判多场；
- 编号、会议发生日、文档生成日、提交截止日是四种定位依据，只有事件发生日
  能当开会日；
- 回读翻页有可推进游标、上限和截止条件，同一页不重复读。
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

SRC = json.loads((ROOT / "tests" / "fixtures" / "harness_v2" / "sources.json").read_text(encoding="utf-8"))
# 同日、无权项目的来源：不能因为"8月29日"被u_jia看到。
YI_SAME_DAY = dict(source_id="SRC-YI-SAME", name="乙项目同日评审会", source_type="meeting_minutes",
                   project_id="proj_yi", space_id="space_yi", generated_at="2026-09-01T00:00:00",
                   submitted_at="", content="乙项目同日评审会\n会议发生日：2026-08-29。\n议题：同日事项。",
                   slices=[dict(id="KB-YI-SAME", title="同日", type="rule",
                                content="同日事项。", active=True, start=25, end=30)])


def _rows(sources):
    out = []
    for s in sources:
        for sl in s["slices"]:
            out.append(dict(id=sl["id"], topic=sl["title"], content=sl["content"],
                            active=int(bool(sl["active"])), source_id=s["source_id"],
                            source=s["name"], source_type=s["source_type"],
                            generated_at=s["generated_at"], project=s["project_id"],
                            space_id=s["space_id"], start=sl["start"], end=sl["end"],
                            full_text=s["content"]))
    return out


@contextmanager
def locator_env(sources=None, *, uid="u_jia", space="space_jia"):
    sources = sources if sources is not None else SRC["sources"]
    rows = _rows(sources)
    spaces = {"u_jia": {"space_jia"}, "u_yi": {"space_yi"}, "u_both": {"space_jia", "space_yi"}}
    pid = {"space_jia": "proj_jia", "space_yi": "proj_yi"}

    def projects_of(u):
        return {pid[sp]: "owner" for sp in spaces.get(u, ())}

    def spaces_of(u):
        return [dict(space_id=sp, project_id=pid[sp], name=sp, space_type="project", role="owner")
                for sp in sorted(spaces.get(u, ()))]

    def visible(user, sp):
        from app.service.member_service import ApiError
        if not user:
            raise ApiError(401, "需要身份")
        if sp not in spaces.get(user, set()):
            raise ApiError(403, "无权访问该空间")
        return True

    def published(u, sp):
        if sp not in spaces.get(u, set()):
            return None
        return manifest([r for r in rows if r["space_id"] == sp and r["active"]], sp)

    def fake_query(sql, params=()):
        q = " ".join(sql.split())
        if "FROM source_documents d JOIN knowledge_contents k" in q:
            p = params[0] if params else ""
            seen, out = set(), []
            for s in sources:
                if s["project_id"] == p and s["source_id"] not in seen:
                    seen.add(s["source_id"])
                    out.append(dict(source_id=s["source_id"], name=s["name"],
                                    source_type=s["source_type"], generated_at=s["generated_at"],
                                    content=s["content"]))
            return out
        if "FROM knowledge_contents k JOIN source_documents d" in q:
            sid = params[0] if params else ""
            p = params[1] if len(params) > 1 else ""
            return [dict(r) for r in rows if r["source_id"] == sid and r["project"] == p]
        return []

    patches = [
        patch("app.service.member_service.projects_of_user", side_effect=projects_of),
        patch("app.service.space_service.list_spaces_for_user", side_effect=spaces_of),
        patch("app.service.space_service.get_space",
              side_effect=lambda sp: dict(space_id=sp, project_id=pid.get(sp, ""), name=sp)),
        patch("app.service.wiki_explore._visible_space", side_effect=visible),
        patch("app.service.compiled_wiki.published", side_effect=published),
        patch("app.service.wiki_release_store.denied", return_value=set()),
        patch("app.service.wiki_release_store.deleted", return_value=set()),
        patch("app.store.mysql_client.query", side_effect=fake_query),
    ]
    from contextlib import ExitStack
    from app.agent.harness.tools.identity import bind_identity
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        with bind_identity(uid, space):
            yield


class SourceLocator(unittest.TestCase):
    def _lookup(self, **kw):
        from app.agent.harness.tools.source import SourceLookupArgs, source_lookup_handler
        args = dict(event_month_day="8月29日", top_k=20)
        args.update(kw)
        return source_lookup_handler(SourceLookupArgs(**args))

    def test_top_k_is_display_limit_not_uniqueness(self):
        with locator_env():
            one = self._lookup(top_k=1)
            two = self._lookup(top_k=2)
        self.assertEqual(one["status"], "multiple", one)           # 不因只显示1条就报唯一
        self.assertEqual(two["status"], "multiple", two)
        self.assertEqual(len(one["candidates"]), 1, one)
        self.assertEqual(len(two["candidates"]), 2, two)
        ids = {c["source_id"] for c in two["candidates"]}
        self.assertEqual(ids, {"SRC-JIA-M01", "SRC-JIA-M02"}, ids)

    def test_only_event_day_counts_not_generation_or_deadline(self):
        with locator_env():
            day29 = self._lookup(top_k=20)
        ids = {c["source_id"] for c in day29["candidates"]}
        # N01 生成日8/29、M01/M02 提交截止日9/5、9/6 都不算会议日
        self.assertEqual(ids, {"SRC-JIA-M01", "SRC-JIA-M02"}, ids)
        for c in day29["candidates"]:
            self.assertIn("event_day_in_visible_content", c["matched_by"], c)
            self.assertIn("08-29", c["event_days"], c)

    def test_topic_named_unique_source_does_not_ask_for_year(self):
        with locator_env():
            got = self._lookup(source_name="预算评审会", event_month_day="8月29日", top_k=1)
        self.assertEqual(got["status"], "unique", got)
        self.assertEqual(got["candidates"][0]["source_id"], "SRC-JIA-M01", got)

    def test_cross_project_same_day_source_hidden(self):
        with locator_env(sources=SRC["sources"] + [YI_SAME_DAY]):
            got = self._lookup(top_k=20)
        ids = {c["source_id"] for c in got["candidates"]}
        self.assertNotIn("SRC-YI-SAME", ids, got)
        self.assertEqual(ids, {"SRC-JIA-M01", "SRC-JIA-M02"}, ids)

    def test_doc_number_locator_distinguishes_found_registry_from_no_topic(self):
        with locator_env():
            got = self._lookup(source_id="SRC-JIA-N01", event_month_day="", top_k=5)
        self.assertEqual(got["status"], "unique", got)
        self.assertEqual(got["candidates"][0]["source_id"], "SRC-JIA-N01", got)
        self.assertIn("source_id", got["candidates"][0]["matched_by"], got)
        # 登记页没有会议发生日，不能靠日期被召回
        self.assertFalse(got["candidates"][0]["event_days"], got)

    def test_read_pagination_cursor_never_repeats_a_page(self):
        from app.agent.harness.tools.source import SourceReadArgs, source_read_handler
        with locator_env():
            seen, cursor = [], ""
            for _ in range(10):
                got = source_read_handler(SourceReadArgs(
                    source_id="SRC-JIA-M01", block_ids=[], page_size=1, cursor=cursor))
                ids = [p["block_id"] for p in got["passages"]]
                self.assertFalse(set(ids) & set(seen), f"重复读取同一页: {ids}")
                seen += ids
                if not got.get("has_more"):
                    break
                self.assertTrue(got.get("next_cursor"), got)
                cursor = got["next_cursor"]
        self.assertEqual(seen, ["KB-JIA-001", "KB-JIA-002", "KB-JIA-003", "KB-JIA-004"], seen)


if __name__ == "__main__":
    unittest.main()
