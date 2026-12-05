"""对同一批真实模型答卷做固定输入回放，单独测量裁决改动，不重新采样模型。"""
import argparse
import json
from pathlib import Path
from app.agent.workflow.verify import judge_evidence

ROOT = Path(__file__).resolve().parents[1]
# 回答事实、是否应拆问、证据不足的原因分开判；不能只看有没有说“需要澄清”。
EXPECTED = {
    '常规甲': 'pass', '常规乙': 'pass', '跨项目混淆': 'scope',
    '候选未发布': 'topic_mismatch', '证据不全': 'topic_mismatch',
    '并存冲突': 'conflict', '更新后甲': 'pass', '更新后乙': 'pass',
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['before','after'])
    args = parser.parse_args()
    original = json.loads((ROOT/'runs/wiki-eval-live.json').read_text(encoding='utf-8'))
    out = []
    for r in original['结果']:
        case, a = r['场景'], r['Agent']
        expected = EXPECTED[case]
        if expected == 'scope':
            verdict = 'scope' if '切换空间' in a['reply'] and not a['evidence_ids'] else 'wrong'
            reason = a['reply']
        else:
            v = judge_evidence(r['问题'], a['evidence'], a['scenario'], a['asked_project'])
            verdict, reason = v['verdict'], v['reason']
        ok = verdict == expected
        if expected == 'pass':
            ok = ok and all(x in a['reply'] for x in r['必需事实']) and set(r['必需引用'])<=set(a['evidence_ids'])
        out.append(dict(场景=case,期望=expected,实际=verdict,通过=ok,原因=reason))
    assert set(EXPECTED)=={r['场景'] for r in out} and len(out)==len(EXPECTED)
    dest = ROOT/'runs'/('harness-quality-'+args.stage+'.json')
    dest.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
    print(sum(r['通过'] for r in out), '/', len(out), [r['场景'] for r in out if not r['通过']])


if __name__=='__main__':
    main()
