"""冻结合成资料的小规模真实模型试验，不修改业务数据库或默认入口。"""
import asyncio,json,tempfile
from pathlib import Path
from app.service.llm_wiki_compiler import compile_book

async def run():
    def row(kid,content,space='space_jia'):
        return dict(id=kid,space_id=space,active=True,content=content)
    rows=[row('V-budget','星港试点投放预算为731万元。'),
          row('V-review','星港试点投放预算按季度复核。'),
          row('V-approval','星港试点预算调整须经李四批准。预算调整使用申请流程。'),
          row('V-process','申请流程：提交申请表后交李四审核。'),
          row('V-other','乙项目预算956万元。','space_yi')]
    results=[]
    with tempfile.TemporaryDirectory() as tmp:
        initial=await compile_book('space_jia',rows,tmp)
        merged=any({'V-budget','V-review'}<=set(k for c in p['claims'] for k in c['evidence_ids']) for p in initial['pages'])
        results.append(dict(检查='跨文档预算归并',通过=merged))
        budget_pages=[p for p in initial['pages'] if any('V-budget' in c['evidence_ids'] for c in p['claims'])]
        process_pages=[p for p in initial['pages'] if any('V-process' in c['evidence_ids'] for c in p['claims'])]
        results.append(dict(检查='预算与操作主题分离',通过=bool(budget_pages and process_pages) and budget_pages[0]['title']!=process_pages[0]['title']))
        results.append(dict(检查='明确关系生成可追溯页面链接',通过=any(p['links'] for p in initial['pages'])))
        results.append(dict(检查='空间隔离',通过='956' not in json.dumps(initial,ensure_ascii=False)))
        rows[0]=row('V-budget-new','星港试点投放预算调整为842万元。')
        updated=await compile_book('space_jia',rows,tmp)
        text=json.dumps(updated,ensure_ascii=False)
        results.append(dict(检查='增量来源变化后重编译',通过='842' in text and '731' not in text and updated['fingerprint']!=initial['fingerprint']))
        rows=[r for r in rows if r['id']!='V-approval']
        withdrawn=await compile_book('space_jia',rows,tmp)
        results.append(dict(检查='撤回旧证据',通过='V-approval' not in json.dumps(withdrawn)))
        results.append(dict(检查='持久化',通过=json.loads((Path(tmp)/'book.json').read_text(encoding='utf-8'))==withdrawn))
    output=dict(通过=all(r['通过'] for r in results),检查=results,初次=initial,更新=updated,撤回=withdrawn,
                边界='真实模型，合成证据；重编译尚非局部增量更新；无人工发布、无正式问答接入。')
    Path('runs/llm-wiki-pilot.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(results,ensure_ascii=False));assert output['通过'],'试验未通过，不接管正式入口'

if __name__=='__main__':asyncio.run(run())
