"""保留集：范围不明确时宁可保守，不把正文提及的词强行当标签。"""
import unittest
from app.agent.harness.scope import scoped


class ScopeContract(unittest.TestCase):
    def setUp(self):
        self.rows=[dict(topic='值班补助',content=s) for s in ['工作日：补助四十元。','节假日：补助八十元。']]

    def test_另一业务维度可以直接回答(self):
        self.assertEqual(scoped('工作日的值班补助？',self.rows)[2],self.rows[:1])

    def test_混合通则不能被悄悄丢弃(self):
        self.assertIsNone(scoped('工作日的值班补助？',self.rows+[dict(topic='值班补助',content='通用补助标准九十元。')]))

    def test_不猜否定与双范围(self):
        for q in ['不是工作日的值班补助？','工作日和节假日的值班补助？']:
            self.assertIsNone(scoped(q,self.rows))

    def test_含例外的条款不是单一范围(self):
        self.rows[0]['content']='工作日：参照节假日办理。'
        self.assertIsNone(scoped('工作日的值班补助？',self.rows))
