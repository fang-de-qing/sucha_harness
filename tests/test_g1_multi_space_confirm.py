"""G1 多空间确认逐空间复核：失败先行断言。

契约（执行文档 G1）：
- 确认待办按每个相关空间保存发布号与分组证据 ID；
- 提交时逐空间重验身份、版本与当前引用；
- 任一空间撤回/换版/撤权 → 不写反馈、不出回执，要求重新查；
- 双击/并发重放 → 只产生一次真实回执。
单空间历史键形与既有契约保持不变（test_harness_edges 已覆盖）。
"""
import asyncio
import unittest
from unittest.mock import patch

from app.agent.harness.control import ask
from app.service import session_store


class G1MultiSpaceConfirm(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.key = session_store.scope_key(
            "confirm", "u_wang", ["space_jia", "space_yi"], "对话G1")

    def tearDown(self):
        session_store.drop(self.key)

    def _prompt(self, *, releases=None, by_space=None):
        """构造多空间确认待办：逐空间发布号 + 分组证据 ID。

        同时带旧单数字段（release/ids/space），让未改造的旧代码也能进入校验，
        从而以"只校首空间"的业务错误暴露问题，而不是 KeyError 崩溃。
        """
        releases = releases or {"space_jia": "版本甲", "space_yi": "版本乙"}
        p = dict(space="space_jia", spaces=["space_jia", "space_yi"],
                 release=releases["space_jia"], ids=["KB-JIA-1", "KB-YI-1"],
                 run_id="r-g1", releases=releases,
                 by_space=by_space or {"space_jia": ["KB-JIA-1"],
                                       "space_yi": ["KB-YI-1"]})
        return p

    def _published_side_effect(self, versions):
        """按空间返回已发布清单；versions[space]=draft_id，None 表示撤回/无权限。"""
        def pub(user, space):
            v = versions.get(space)
            if v is None:
                return None
            ids_key = "KB-JIA-1" if space == "space_jia" else "KB-YI-1"
            return {"draft_id": v, "records": {ids_key: {}}}
        return pub

    def _patches(self, versions, readable=None):
        readable = readable if readable is not None else ["space_jia", "space_yi"]
        return (
            patch("app.service.space_service.list_spaces_for_user",
                  return_value=[{"space_id": s} for s in readable]),
            patch("app.service.space_service.resolve_space",
                  side_effect=lambda space_id=None, project_id=None: (
                      ("space_jia", "proj_jia") if (space_id == "space_jia" or project_id == "proj_jia")
                      else ("space_yi", "proj_yi"))),
            patch("app.service.compiled_wiki.published",
                  side_effect=self._published_side_effect(versions)),
            patch("app.service.feedback_store.submit", return_value={"id": "回执G1"}),
        )

    async def _submit(self):
        with patch("app.config.rollout.is_shadow", return_value=False):
            return await ask("请负责人确认", user_id="u_wang", session_id="对话G1",
                             space_ids=["space_jia", "space_yi"], space_id="space_jia")

    async def test_甲乙均有效一次提交产生回执(self):
        """甲乙两空间版本/引用/权限都有效 → 一次回执。"""
        session_store.exchange_prompt(self.key, self._prompt())
        ps = self._patches({"space_jia": "版本甲", "space_yi": "版本乙"})
        with ps[0], ps[1], ps[2], ps[3] as submit:
            r = await self._submit()
        self.assertTrue(r.get("confirmation_id"), "甲乙均有效应产生回执")
        submit.assert_called_once()

    async def test_乙换版不得提交回执(self):
        """乙空间发布号与待办不一致 → 整批不提交。"""
        session_store.exchange_prompt(self.key, self._prompt())
        ps = self._patches({"space_jia": "版本甲", "space_yi": "版本乙新"})
        with ps[0], ps[1], ps[2], ps[3] as submit:
            r = await self._submit()
        self.assertFalse(r.get("confirmation_id"))
        submit.assert_not_called()
        self.assertIn("变化", r.get("reply", ""))

    async def test_乙撤权不得提交回执(self):
        """乙空间不再可读 → 整批不提交（403 权限边界或空回执均可），且不泄露乙的数据。"""
        from app.service.member_service import ApiError
        session_store.exchange_prompt(self.key, self._prompt())
        ps = self._patches({"space_jia": "版本甲", "space_yi": "版本乙"},
                           readable=["space_jia"])
        with ps[0], ps[1], ps[2], ps[3] as submit:
            try:
                r = await self._submit()
                self.assertFalse(r.get("confirmation_id"))
            except ApiError as exc:
                self.assertEqual(exc.status, 403)  # 按权限边界拒绝，等价于不出回执
        submit.assert_not_called()

    async def test_双击并发重放只产生一次回执(self):
        """同键并发提交 → 只有一个拿到回执（待办原子消费）。"""
        session_store.exchange_prompt(self.key, self._prompt())
        ps = self._patches({"space_jia": "版本甲", "space_yi": "版本乙"})
        with ps[0], ps[1], ps[2], ps[3] as submit:
            results = await asyncio.gather(self._submit(), self._submit())
        got = [bool(r.get("confirmation_id")) for r in results]
        self.assertEqual(sum(got), 1, f"并发两次应只一次回执，实际 {got}")
        submit.assert_called_once()

    async def test_逐空间分组证据_id_缺失不得提交(self):
        """待办按空间分组存证据；某空间分组缺失也须拒绝。"""
        prompt = self._prompt(by_space={"space_jia": ["KB-JIA-1"]})  # 少了乙组
        session_store.exchange_prompt(self.key, prompt)
        ps = self._patches({"space_jia": "版本甲", "space_yi": "版本乙"})
        with ps[0], ps[1], ps[2], ps[3] as submit:
            r = await self._submit()
        self.assertFalse(r.get("confirmation_id"))
        submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
