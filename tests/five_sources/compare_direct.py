"""同模型、同问题、同批合成原文直答，不用于真实私有资料。不启用工具或治理流程。"""
import asyncio,json
from pathlib import Path
from app.capability.llm import complete
from app.config.settings import settings
from tests.five_sources.run import read,ROOT
OUT=ROOT.parents[1]/"runs"
async def main():
    docs=read("materials.json")
    checks=read("checks.json")
    actual=json.loads((ROOT/"reports"/"最近实测.json").read_text(encoding="utf-8"))
    versions=actual["版本映射"]
    selected=[q for q in checks if q["id"] in ("Q01","Q02","Q03","Q04","Q05","Q11","Q12","Q13","Q14","Q15","Q16","Q17","Q18","Q19","Q20","Q21")]
    raw="\n".join(f"{versions[d['id']]} {d['project']}项目《{d['source_name']}》：{d['content']}" for d in docs)
    results=[]
    for q in selected:
        prev=next((x["question"] for x in checks if x["id"]==q.get("previous")),"")
        question=f"业务日期：{q['day']}；阶段：{q['stage']}；上一问：{prev}；本轮：{q['question']}"
        reply=await complete("直接依据下列合成资料回答，引用所用版本编号。不知道时请澄清。",raw+"\n"+question)
        ok=all(p in reply for p in q["points"]) and all(any(v in reply for v in versions[k]) for k in q["must"]+q.get("also",[])) and not any(v in reply for k in q["forbid"] for v in versions[k])
        results.append(dict(题号=q["id"],回答=reply,通过=ok))
    (OUT/"direct-comparison.json").write_text(json.dumps(dict(模型=settings.llm.model,结果=results),ensure_ascii=False,indent=2),encoding="utf-8")
    by={r["题号"]:r for r in actual["结果"]}
    lines=["# 五源事件：更新与直答对照","","所有材料均为合成数据。更新证据来自真实应用回滚验收，不污染线上库。","","|同一原问|确认前|已确认但未生效|生效后|","|---|---|---|---|"]
    for keys in zip(("Q01","Q02","Q03","Q04","Q05"),("Q06","Q07","Q08","Q09","Q10"),("Q11","Q12","Q13","Q14","Q15")):
        lines.append("|"+by[keys[0]]["问题"]+"|"+"|".join(by[k]["回答"].replace("\n"," ").replace("|","／") for k in keys)+"|")
    lines+=["","预算 v2→v3 固定同批八问见 [预算八问回放](预算八问回放.md)。","","## 同模型直答基线",f"仅比较双项目成员获准读取的合成资料：{len(results)} 个检查点，直答通过 {sum(r['通过'] for r in results)} 个，Harness 通过 {sum(not by[r['题号']]['问题明细'] for r in results)} 个。直答保留原文、版本标识、阶段与前问，不提供版本库、权限规则或工具。只比较要点、必引和禁引，不等同于生产准确率；两者非同一次模型采样。","", "逐题直答见 direct-comparison.json；业务回答、全部证据及澄清原因见五源测试包最近实测。"]
    (OUT/"iteration-report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
if __name__=="__main__": asyncio.run(main())

