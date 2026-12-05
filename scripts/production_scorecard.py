"""从逐轮原始观测计算效率、引用准确度与跨重复稳定性；保持任务和请求的分母不同。"""
import argparse,json,math,re
from pathlib import Path
from statistics import mean,median

def calculate(paths):
    datasets=[json.loads(p.read_text(encoding='utf8')) for p in paths]
    assert len({(d['模型'],d['温度']) for d in datasets})==1
    outcomes={}
    required={'短答续办','同范围真冲突','草案混入','撤旧启新','复合题缺项','空间约束'}
    assert len(datasets)>=2
    for d in datasets:
        assert len(d['结果'])==len(required) and {r['场景'] for r in d['结果']}==required
    gold={'短答续办':{'E2'},'同范围真冲突':{'D1','D2'},'撤旧启新':{'N1'},'复合题缺项':{'B1'}}
    for group in ('Agent','直答'):
        times=[];errors=0;traces=set();calls=inputs=outputs=tool_calls=missing=extra=tp=fn=tasks=count=0
        for d in datasets:
            assert set(gold)<={r['场景'] for r in d['结果']}
            for r in d['结果']:
                tasks+=1;last=r['对话'][-1][group]
                if r['场景'] in gold:
                    expected=gold[r['场景']]
                    ids={m[0] for m in r['材料']}
                    found={i for i in ids if re.search(r'(?<![A-Za-z0-9])'+re.escape(i)+r'(?![A-Za-z0-9])',last)}
                    tp+=len(expected&found);fn+=len(expected-found);extra+=len(found-expected)
                for t in r['对话']:
                    m=t[group+'观测'];times.append(m['duration_ms'])
                    assert m['trace_id'] not in traces
                    traces.add(m['trace_id']);errors+=m['errors']
                    count+=1;calls+=m['llm_calls'];tool_calls+=m['tool_calls']
                    inputs+=m['prompt_tokens'];outputs+=m['completion_tokens'];missing+=m['usage_missing']
        assert not missing,'用量缺失时禁止宣称准确节省'
        outcomes[group]=dict(对话任务=tasks,用户轮数=count,模型调用=calls,工具调用=tool_calls,
            输入token=inputs,输出token=outputs,每任务总token=round((inputs+outputs)/tasks,2),
            轨迹覆盖率=len(traces)/count,失败事件=errors,模型用量覆盖率=(calls-missing)/calls if calls else None,每轮时延中位毫秒=round(median(times),2),每轮P95毫秒=sorted(times)[math.ceil(.95*count)-1],
            引用命中=tp,多引=extra,漏引=fn,引用精确率=tp/(tp+extra),引用召回率=tp/(tp+fn))
    a,b=outcomes.values()
    outcomes['相对直答']=dict(总token节省率=1-a['每任务总token']/b['每任务总token'],
                         模型调用减少率=1-a['模型调用']/b['模型调用'],
                         P95时延减少率=1-a['每轮P95毫秒']/b['每轮P95毫秒'])
    return outcomes

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('inputs',type=Path,nargs='+');p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();report=calculate(args.inputs)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
