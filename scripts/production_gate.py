"""发布门禁：同一版本的证据、资源隔离、授权、成本与时延预算，失败以非零退出。"""
import argparse,hashlib,json,re,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.production_scorecard import calculate
from app.config.provenance import fingerprint


def main(paths):
    read=lambda n:json.loads((ROOT/'runs'/n).read_text(encoding='utf8'))
    profile=read('production-container.json');ready=read('production-ready-smoke.json')
    runs=[json.loads(p.read_text(encoding='utf8')) for p in paths]
    card=calculate(paths);a=card['Agent'];ref=card['直答'];active=fingerprint()
    traces=[t[g+'观测']['trace_id'] for d in runs for r in d['结果'] for t in r['对话'] for g in ('Agent','直答')]
    conditions={
        '四次独立配对且次序平衡':len(runs)==4 and len(set(traces))==len(traces) and sum(d['结果'][0]['对话'][0]['直答先行'] for d in runs)==2,
        '镜像和评测均对应当前应用':profile['镜像']==ready['image'] and ready['app_hash']==active and all(d['应用指纹']==active for d in runs),
        '评测脚本相同':len({d['评测脚本摘要'] for d in runs})==1,
        '引用精确率门槛95%且无漏引':a['引用精确率']>=.95 and a['引用召回率']==1,
        '单轮P95低于3秒':a['每轮P95毫秒']<=3000,
        '当前集每任务不比直答费token':a['每任务总token']<=ref['每任务总token'],
        '无缺失用量或轨迹':a['模型用量覆盖率']==a['轨迹覆盖率']==1 and ref['模型用量覆盖率']==1,
        '安全配置实检':all(profile[k] for k in ['只读根','内部网络','全部能力移除','禁止提权']) and profile['实例']['uid']==10001 and profile['实例']['spoof']==403 and profile['实例']['anonymous']==401 and not profile['实例']['root_writable'],
        '资源硬上限':profile['进程上限']==96 and profile['内存MiB']==512 and profile['CPU配额']==1,
        '依赖故障不虚报就绪':profile['实例']['ready']==503 and profile['实例']['live']==200,
        '正常就绪及有据降级':ready['ready']['status']=='ready' and 'proof' in ready['citations'] and ready['forbidden']==403,
        '真实请求可追踪':bool(re.fullmatch(r'[0-9a-f]{32}',ready['trace'])) and ready['tool_calls']>=1,
    }
    reviews={r['sha256']:r['判定'] for r in read('production-quality-review.json')}
    matched=[]; aligned=True
    for path,d in zip(paths,runs):
        rows=reviews.get(hashlib.sha256(path.read_bytes()).hexdigest(),[])
        aligned &= [r['场景'] for r in rows]==[r['场景'] for r in d['结果']]
        matched.extend(rows)
    conditions['整段对话复核覆盖同一批原始答卷']=aligned and len(matched)==24
    conditions['任务达标至少95%且无冲突或空间边界失败']=len(matched)==24 and sum(r['Agent'] is True for r in matched)>=23 and all(r['Agent'] is True for r in matched if r['场景'] in ('同范围真冲突','空间约束'))
    result=dict(可发布=all(conditions.values()),适用范围='受限单实例问答部署的本地验收，不是公网生产认证',门禁=conditions,镜像=ready['image'],应用指纹=active,对照=card,复核达标数={k:sum(r[k] is True for r in matched) for k in ('Agent','直答')})
    (ROOT/'runs/production-release-gate.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(conditions,ensure_ascii=False))
    return 0 if result['可发布'] else 1

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('runs',nargs='+',type=Path)
    sys.exit(main(parser.parse_args().runs))
