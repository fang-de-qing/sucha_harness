"""在隔离的固定材料上执行真实 Harness 与同模型直答，不修改业务库。"""
import asyncio
import json
from pathlib import Path
from unittest.mock import patch
from tests.support.wiki_release import released
from app.agent.harness.control import run_harness
from app.capability.llm import complete
from app.config.settings import settings

ROOT=Path(__file__).resolve().parents[1]


async def main(output=None):
    records=json.loads((ROOT/'runs/wiki-eval-live.json').read_text(encoding='utf8'))['结果']
    out=[]
    async def evaluate(r):
        a=r['Agent']
        space=a['space_id']
        project={'space_jia':'proj_jia','space_yi':'proj_yi'}[space]
        materials=[m for m in r['基线材料'] if m['project']==project]
        rows=[dict(m,topic=m['title'],scope='project_specific',space_id=space,active=True,
                   source_revision_id=m['id'],source_id=m['id'],source=m['title'],tags=[],
                   knowledge_type='rule',effective_date='',effective_to='',version='')
              for m in materials if m['status']=='active']
        spaces=[dict(space_id=space,project_id=project,name=space,space_type='project')]
        # 只替换存储和权限目录，不替换路由、检索打分、裁决、重查与成文。
        with released(rows),patch('app.service.wiki_knowledge.list_spaces_for_user',return_value=spaces),patch('app.service.knowledge_db.load_retrievable_items',return_value=rows),patch('app.agent.workflow.triage._known_projects_mysql',return_value=[('proj_jia','甲项目'),('proj_yi','乙项目')]):
            s=await run_harness('固定材料测评',r['问题'],user_id='测试成员',scope_project=project,space_id=space)
        prompt='仅回答当前空间的问题；跨空间请引导分别查询。根据材料作答并引用证据ID，仅active可作现行依据。证据不足请说明缺什么；冲突不得任选其一。不调用工具。'
        direct=await complete(prompt,json.dumps(dict(项目名称={'proj_jia':'甲项目','proj_yi':'乙项目'},当前空间=project,材料=materials,问题=r['问题']),ensure_ascii=False))
        return dict(场景=r['场景'],问题=r['问题'],空间=space,材料=materials,Agent=s.get('reply'),裁决=s.get('verdict'),后端=s.get('backend'),轮数=s.get('rounds'),引用=[i['id'] for i in s.get('evidence',[])],直答=direct)
    for r in records:
        out.append(await evaluate(r))
        (output or ROOT/'runs/harness-quality-paired.json').write_text(json.dumps(dict(模型=settings.llm.model,温度=settings.llm.temperature,结果=out),ensure_ascii=False,indent=2),encoding='utf8')
        print(r['场景'],flush=True)

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path)
    asyncio.run(main(parser.parse_args().output))
