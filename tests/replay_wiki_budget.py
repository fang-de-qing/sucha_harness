"""同题复测：明确重放旧预算规则，不冒充旧版本完整系统。"""
import json
from pathlib import Path
from unittest.mock import patch
from tests.test_wiki_knowledge import item
from app.service import wiki_knowledge as wiki

def run():
    rows=[item("V-%02d"%i,content=("目标限额为842万元。"+"背景"*995) if i==12
               else "常规说明"+"文字"*998) for i in range(13)]
    # 旧实现先计算整页成本，超限直接跳过，页内目标条目同时丢失。
    before=[] if sum(len(r["content"]) for r in rows)>24000 else rows
    with patch.object(wiki,"list_spaces_for_user",return_value=[
        dict(space_id="space_jia",project_id="proj_jia",name="甲项目")]), patch.object(
            wiki,"load_retrievable_items",return_value=rows):
        after=wiki.search_pages("reader","proj_jia","目标限额是多少","2026-11-30")
    ids=[c["item"]["id"] for c in after["candidates"]]
    result=dict(问题="目标限额是多少",材料=rows,目标ID="V-12",
                旧规则说明="按原整页超限跳过规则作算法重放，非旧服务实测",
                优化前候选数=len(before),优化前命中=False,
                优化后候选ID=ids,优化后前五命中="V-12" in ids[:5],
                优化后字符数=sum(len(c["item"]["content"]) for c in after["candidates"]),
                舍弃=after["dropped"])
    assert result["优化后前五命中"] and result["优化后字符数"]<=24000
    Path("runs/wiki-budget-replay.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print("旧预算规则零召回；优化后目标进入前五，总预算合规。")

if __name__=="__main__":run()
