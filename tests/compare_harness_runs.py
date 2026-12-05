"""对同评分脚本的两个 HTTP 全链路答卷做逐项配对，拒绝静默忽略漏题。"""
import argparse
import json
from collections import Counter
from pathlib import Path


def compare(old,new):
    assert old['测试脚本摘要']==new['测试脚本摘要'] and (old['模型'],old['温度'])==(new['模型'],new['温度'])
    assert len(old['结果'])==len(new['结果'])>0
    counts=Counter()
    per={}
    for a,b in zip(old['结果'],new['结果']):
        assert (a['组'],a['场景'],a['问题'],set(a['断言']))==(b['组'],b['场景'],b['问题'],set(b['断言']))
        x,y=all(a['断言'].values()),all(b['断言'].values())
        assert x==a['通过'] and y==b['通过']
        counts['旧版通过']+=x;counts['新版通过']+=y
        counts['改善']+=not x and y;counts['退步']+=x and not y
        pair=per.setdefault((a['组'],a['场景']),[])
        pair.append([x,y])
    repeat=[v for v in per.values() if len(v)==2]
    return dict(counts,检查点=len(new['结果']),不重复的场景组合=len(per),
                重复两次的组合数=len(repeat),连续两次通过=dict(旧版=sum(all(p[0] for p in v) for v in repeat),
                                          新版=sum(all(p[1] for p in v) for v in repeat)))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for arg in ('old','new','output'):p.add_argument(arg,type=Path)
    args=p.parse_args()
    report=compare(*[json.loads(path.read_text(encoding='utf8')) for path in (args.old,args.new)])
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(report)
