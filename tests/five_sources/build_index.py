"""按冻结检查点生成供评审阅读的目录，不修改用例或上传业务数据。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def main():
    def read(name):
        return json.loads((ROOT/"data"/name).read_text(encoding="utf-8-sig"))
    lines = ["# 五源测试集：材料与用例索引", "", "## 资料（甲乙共享一个业务背景）",
             "", "| 标识 | 项目 | 原始来源 | 知识类别 | 原文标题 |", "|---|---|---|---|---|"]
    types = dict(product_doc="产品文档", project_plan="项目方案", meeting_note="会议记录",
                 group_chat="群聊记录", case="历史案例")
    kinds = dict(rule="规则制度",operation="操作说明",lesson="历史经验",progress="项目进展")
    for d in read("materials.json"):
        lines.append(f"| {d['id']} | {d['project']} | {types[d['source_type']]} | {kinds[d['knowledge_type']]} | {d['source_name']} |")
    for stage in ("候选","已确认","已生效","撤回后"):
        lines += ["", "## "+stage, "", "| 题号 | 身份／日期 | 原问（承接轮次） | 预期 | 必引 | 禁引 |",
                  "|---|---|---|---|---|---|"]
        for q in read("checks.json"):
            if q["stage"] != stage:
                continue
            must = "、".join(q["must"]+q.get("also",[])) or "—"
            avoid = "、".join(q["forbid"]) or "—"
            target = "、".join(q["points"]) if q["behavior"]=="answer" else "需要澄清"
            prev = "（承接"+q["previous"]+"）" if q.get("previous") else ""
            lines.append(f"| {q['id']} | {q['user']}／{q['day']} | {q['question']}{prev} | {target} | {must} | {avoid} |")
    (ROOT/"逐题索引.md").write_text("\n".join(lines)+"\n",encoding="utf-8")

if __name__=="__main__":
    main()
