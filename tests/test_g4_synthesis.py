"""G4 综述质量与最终验收：失败先行断言。

契约（执行文档 G4）：
- 成文侧按问法识别精准问答/综述；
- 综述对有效材料中明确的议题、决定、后续行动逐项核验，缺项针对现有证据补写，
  不追加无关检索；缺资料不造结论；
- 固定题与独立改写分别跑；预先固定轮数，完整保留失败轮而非选最好一次。
"""
import unittest

from app.agent.harness import synthesis
from app.agent.harness import coverage


class G4AnswerMode(unittest.TestCase):
    def test_精准问答识别(self):
        self.assertEqual(synthesis.detect_answer_mode("甲项目的投放预算是多少？"), "precise")
        self.assertEqual(synthesis.detect_answer_mode("甲和乙谁高？"), "precise")
        self.assertEqual(synthesis.detect_answer_mode("结算周期是什么？"), "precise")

    def test_综述问法识别(self):
        for q in ("总结一下这次会议", "梳理甲乙两个项目的预算和决定",
                  "这次会有哪些决定和后续行动？", "请综述项目进展",
                  "汇总一下议题、决定和待办"):
            self.assertEqual(synthesis.detect_answer_mode(q), "summary", q)

    def test_综述问法强制逐项核验(self):
        """综述问法应产出会议三类事项的待答项，逐项核验。"""
        evidence = [
            {"id": "E1", "content": "议题：设备排期；决定分两批验收；由陈安跟进。"},
        ]
        plan = synthesis.summary_plan("总结这次会议", evidence)
        self.assertEqual(plan["mode"], "summary")
        aspects = [i["aspect"] for i in plan["items"]]
        self.assertIn("会议议题", aspects)
        self.assertIn("会议决定", aspects)
        self.assertIn("后续行动", aspects)
        # 三类都有证据支持，不应列为缺项
        self.assertEqual(plan["coverage"]["missing"], [])

    def test_缺资料不造结论(self):
        """决定缺失时列缺项，不编造决定内容。"""
        evidence = [{"id": "E1", "content": "议题：预算评审。后续由李四跟进。"}]
        plan = synthesis.summary_plan("总结这次会议", evidence)
        self.assertIn("会议决定", plan["coverage"]["missing"])
        # 缺项只报事项名，不带任何具体结论
        for m in plan["coverage"]["missing"]:
            self.assertNotIn("万元", m)

    def test_缺项只补现有证据不追加检索(self):
        evidence = [{"id": "E1", "content": "议题：排期；决定：分两批验收，比例7:3，由陈安跟进。"}]
        draft = "会议讨论排期。"
        patched = synthesis.patch_summary(draft, evidence)
        # 确定事实（7:3）从现有证据补回，带引用，不引入新检索
        self.assertIn("7:3", patched)
        self.assertIn("E1", patched)


class G4AcceptanceDiscipline(unittest.TestCase):
    def test_固定轮数保留失败轮(self):
        """验收驱动固定轮数、不挑选最好一次：失败轮也进报告。"""
        report = synthesis.run_fixed_rounds(
            answers=["好答案", "错答案", "好答案"], n_rounds=3,
            outcomes=[True, False, True])
        self.assertEqual(len(report["rounds"]), 3)
        # 失败轮（错答案）必须保留，不能被"选最好"抹掉
        self.assertTrue(any(not r["pass"] for r in report["rounds"]))
        self.assertFalse(report["all_pass"])

    def test_固定题与独立改写分别跑(self):
        report = synthesis.run_fixed_rounds(answers=["答对"], n_rounds=1)
        self.assertEqual(report["variants"], ["fixed"])
        self.assertTrue(report["all_pass"])


if __name__ == "__main__":
    unittest.main()
