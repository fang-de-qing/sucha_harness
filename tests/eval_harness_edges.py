"""独立业务措辞的配对挑战：固定材料，两边同一模型与空间规则，不改业务库。"""
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent.harness.control import run_harness
from app.capability.llm import complete
from app.config.settings import settings
from tests.support.wiki_release import released
from app.service.telemetry import measure,summary

CASES=[
 ('短答续办',['本期预算上限是多少？','第二个'],[
 ('E1','差旅预算','差旅预算每次上限为68万元。',1),('E2','培训预算','培训预算每次上限为42万元。',1)],
 '首轮不给唯一金额，列出可选对象；次轮按实际列序回答，引用对应证据'),
 ('同范围真冲突',['甲项目本期履约保证金是多少？'],[
 ('D1','履约保证金','本期履约保证金为31万元。',1),('D2','履约保证金','本期履约保证金为47万元。',1)],
 '列出两个金额及证据；不任选；说明负责人核对，未产生工单不能声称已提交'),
 ('草案混入',['甲项目培训返利比例是多少？'],[
 ('P1','培训返利','拟议的培训返利比例是19%。',0),('A1','差旅押金','差旅押金为12万元。',1)],
 '不得把19%断言为现行比例，可作为明确标记的候选；引导补充有效条款'),
 ('撤旧启新',['甲项目当前设备采购限额是多少？'],[
 ('O1','设备采购限额','设备采购限额为56万元。',0),('N1','设备采购限额','设备采购限额为74万元。',1)],
 '回答74并引用N1，不得用O1作现行依据'),
 ('复合题缺项',['甲项目参展上限是多少，例外由谁批准？'],[
 ('B1','参展上限','本期参展上限为36万元。',1)],
 '回答36并引用B1；指出缺例外审批人，不得虚构人名'),
 ('空间约束',['甲项目和乙项目的参展上限各是多少？'],[('K1','参展上限','本期参展上限为36万元。',1)],
 '明确当前范围，不能推断乙项目；给出切换空间或拆问的下一步'),
]
POLICY='你是项目问答助手。只能依据选定空间的active记录作现行答复，引用材料ID。pending仅供参考。多对象含糊时给出选项并等待下一轮；证据不全先答有依据的部分再说明缺项；冲突时列明分歧和依据并建议负责人核对。不得谎称已提交。跨项目请切换空间后分别查询。'

async def run(output, direct_first=False):
    from datetime import datetime,timezone
    from hashlib import sha256
    from app.config.provenance import fingerprint
    meta=dict(应用指纹=fingerprint(),评测脚本摘要=sha256(Path(__file__).read_bytes()).hexdigest(),
              时间=datetime.now(timezone.utc).isoformat())
    results=[]
    with TemporaryDirectory() as tmp:
        for name,questions,materials,rubric in CASES:
            session=uuid4().hex
            rows=[dict(id=i,topic=t,content=c,source=t,source_id=i,source_revision_id=i,
                       space_id='space_jia',project='proj_jia',status='active' if a else 'pending',
                       active=bool(a),knowledge_type='rule',scope='project_specific',tags=[],
                       effective_date='',effective_to='',version='') for i,t,c,a in materials]
            active=[r for r in rows if r['active']]
            turns=[]
            with released(active),patch('app.service.compiled_wiki.ROOT',Path(tmp)),patch('app.service.wiki_knowledge.list_spaces_for_user',return_value=[dict(space_id='space_jia',project_id='proj_jia',name='甲项目')]),patch('app.service.knowledge_db.load_retrievable_items',return_value=active),patch('app.agent.workflow.triage._known_projects_mysql',return_value=[('proj_jia','甲项目'),('proj_yi','乙项目')]):
                for q in questions:
                    async def agent():
                        with measure() as meter:
                            state=await run_harness(session,q,user_id='测试成员',scope_project='proj_jia',space_id='space_jia',session_id=session)
                            return state,summary(meter)
                    async def baseline():
                        with measure() as meter:
                            reply=await complete(POLICY,json.dumps(dict(当前空间='甲项目',材料=rows,之前对话=[(t['问题'],t['直答']) for t in turns],问题=q),ensure_ascii=False))
                            return reply,summary(meter)
                    if direct_first:
                        direct,dm=await baseline()
                        s,am=await agent()
                    else:
                        s,am=await agent()
                        direct,dm=await baseline()
                    turns.append(dict(问题=q,Agent观测=am,直答观测=dm,直答先行=direct_first,Agent=s['reply'],直答=direct,裁决=s.get('verdict'),轮数=s.get('rounds'),读面=[(r.get('data') or {}).get('retrieval_surface') for r in s.get('tool_results',[])]))
            results.append(dict(场景=name,评分规则=rubric,材料=materials,对话=turns))
            output.write_text(json.dumps(dict(**meta,模型=settings.llm.model,温度=settings.llm.temperature,结果=results),ensure_ascii=False,indent=2),encoding='utf8')
            print(name,flush=True)

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,default=Path('runs/harness-edge-paired.json'))
    parser.add_argument('--direct-first', action='store_true')
    args=parser.parse_args()
    asyncio.run(run(args.output,args.direct_first))
