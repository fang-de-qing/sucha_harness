"""G3 四 Skill 与前端续办统一协议：失败先行断言。

契约（执行文档 G3 / 第四节）：
- interaction={id,kind,prompt,choices:[{id,label}],allow_text,expires_at}；
- 提交 resume={interaction_id,choice_id} 或同会话自由文本，汇入同一原任务；
- 点击不增加规划模型调用；过期/拒绝/撤回不复用旧结果；
- 两套 HTTP 入口同契约；管理员写操作不默认写多选首项。
"""
import time
import unittest
from unittest.mock import patch

from app.agent.harness import interaction


class G3InteractionShape(unittest.TestCase):
    def test_统一交互结构(self):
        i = interaction.build(
            kind="source", prompt="你指的是哪场会议？",
            choices=[("SRC-1", "预算会"), ("SRC-2", "返点会")],
            run_id="run-g3", ttl_seconds=60)
        self.assertIn("id", i)
        self.assertEqual(i["kind"], "source")
        self.assertEqual(i["prompt"], "你指的是哪场会议？")
        self.assertEqual(i["choices"], [
            {"id": "SRC-1", "label": "预算会"},
            {"id": "SRC-2", "label": "返点会"}])
        self.assertTrue(i["allow_text"])
        self.assertGreater(i["expires_at"], time.time())

    def test_幂等_id_同输入同id(self):
        a = interaction.build("source", "哪场？", [("a", "A")], "r1", 60)
        b = interaction.build("source", "哪场？", [("a", "A")], "r1", 60)
        self.assertEqual(a["id"], b["id"])

    def test_无候选只问一个具体问题(self):
        i = interaction.build("slot_fill", "要比较当前预算还是方案预算？",
                              [], "r2", 60)
        self.assertEqual(i["choices"], [])
        self.assertTrue(i["allow_text"])

    def test_过期判定(self):
        i = interaction.build("source", "哪场？", [("a", "A")], "r3", -1)
        self.assertTrue(interaction.is_expired(i))

    def test_校验选择_id(self):
        i = interaction.build("source", "哪场？", [("a", "A"), ("b", "B")], "r4", 60)
        self.assertTrue(interaction.valid_choice(i, "b"))
        self.assertFalse(interaction.valid_choice(i, "不存在"))
        self.assertFalse(interaction.valid_choice(interaction.build("source", "哪场？", [], "r5", -1), "a"))


class G3Contracts(unittest.TestCase):
    def test_生产_dto_收resume(self):
        from app.model.dto import ChatDTO
        d = ChatDTO(question="第二个", resume={"interaction_id": "i1", "choice_id": "SRC-2"})
        self.assertEqual(d.resume["choice_id"], "SRC-2")

    def test_两套入口白名单含interaction(self):
        import inspect
        from app.controller import production
        src = inspect.getsource(production)
        self.assertIn("'interaction'", src)

    def test_管理员写操作不默认首空间(self):
        """多选下写操作必须显式单一目标，不跟随 space_ids[0]。"""
        from app.agent.harness.interaction import write_target
        # 多选空间时，未指定写入目标 → 拒绝（不默认第一个）
        self.assertIsNone(write_target(["space_jia", "space_yi"], explicit_target=""))
        # 单空间时可用唯一空间
        self.assertEqual(write_target(["space_jia"], explicit_target=""), "space_jia")
        # 显式指定且在多选范围内 → 用显式目标
        self.assertEqual(write_target(["space_jia", "space_yi"],
                                      explicit_target="space_yi"), "space_yi")
        # 显式目标不在勾选范围 → 拒绝
        self.assertIsNone(write_target(["space_jia", "space_yi"],
                                       explicit_target="space_bing"))


if __name__ == "__main__":
    unittest.main()
