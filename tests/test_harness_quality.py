"""业务事项错配、同义表达与真实冲突的保留回归。"""
import unittest
from app.agent.workflow.verify import judge_evidence


class QualityRegression(unittest.TestCase):
    def check(self, q, rows):
        return judge_evidence(q,[dict(project='甲',topic=t,content=c,status='active',knowledge_type='rule') for t,c in rows],'normal','甲')

    def test_审批不能拿其他金额作答(self):
        v=self.check('甲项目退款由谁批准？',[('甲项目保证金','保证金为十元'),('甲项目限额','限额三百元')])
        self.assertEqual((v['verdict'],v['retryable'],v['evidence']),('topic_mismatch',True,[]))

    def test_同义证据保留且无关冲突不污染(self):
        v=self.check('甲项目退款审批由谁负责？',[('甲项目退费审批','退费由财务经理审批。'),('甲项目保证金','保证金十元'),('甲项目保证金','保证金二十元')])
        self.assertEqual(v['verdict'],'pass')
        self.assertEqual(len(v['evidence']),1)

    def test_同事项冲突仍须确认(self):
        self.assertEqual(self.check('甲项目返利限额多少？',[('甲项目返点','返点限额八百元'),('甲项目返点','返点限额九百元')])['verdict'],'conflict')
