"""可审计的编译规则与零模型成本的 Wiki 结构巡检。"""
from pathlib import Path
from hashlib import sha256
import json

ROOT = Path(__file__).resolve().parents[2] / 'knowledge' / 'governance'


def load_policy():
    files = {str(p.relative_to(ROOT)).replace('\\','/'): p.read_text(encoding='utf-8')
             for p in sorted(ROOT.rglob('*')) if p.is_file() and p.suffix in ('.md','.yaml')}
    checksum = sha256(json.dumps(files, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    compile_files={k:v for k,v in files.items() if k in ('schema.md','compiler.md') or k.startswith('skills/ingest/')}
    compile_digest=sha256(json.dumps(compile_files,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return dict(version='1', digest=checksum, compile_digest=compile_digest, files=files,
                prompt=files['schema.md'] + '\n\n' + files['compiler.md'])


def lint_release(release):
    """检查结构事实；孤立页不视为错误，不推断语义矛盾或过时。"""
    spec=operation('lint')
    for capability in ('read_pages','check_structure'):require_capability(spec,capability)
    if spec['budget'].get('max_model_calls')!=0:raise ValueError('结构巡检禁止模型调用')
    pages = release.get('pages', [])
    records = release.get('records', {})
    ids = {p['id'] for p in pages}
    titles = {p['title']: p['id'] for p in pages}
    covered, connected, findings = set(), set(), []

    def report(code, severity, page='', evidence=''):
        # 按证据修订去重；旧问题的忽略决定不能压住新修订的问题。
        revision = records.get(evidence) if evidence else next((p for p in pages if p['id']==page), None)
        key = sha256(json.dumps([code, page, evidence, revision], ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:24]
        findings.append(dict(id=key, code=code, severity=severity,
                             page_id=page, evidence_id=evidence))

    for p in pages:
        rules = {records[i]['content'] for c in p.get('claims',[]) for i in c.get('evidence_ids',[])
                 if i in records and records[i].get('knowledge_type')=='rule'}
        if len(rules)>1:
            report('规则表述不同，请核对范围（非冲突裁决）', 'warning', p['id'])
        for c in p.get('claims', []):
            if not c.get('evidence_ids'):
                report('缺少引用', 'error', p['id'])
            for i in c.get('evidence_ids', []):
                covered.add(i)
                if i not in records or c['text'] not in records[i]['content']:
                    report('引用失效', 'error', p['id'], i)
        for link in p.get('links', []):
            target = link.get('target_id') or titles.get(link.get('target'))
            i = link.get('evidence_id')
            if target not in ids:
                report('悬空链接', 'error', p['id'], i)
            else:
                connected.update((p['id'], target))
            if i not in records or not link.get('quote') or link['quote'] not in records[i]['content']:
                report('关系缺少原句', 'error', p['id'], i)
    for i in records.keys() - covered:
        report('分块未覆盖', 'error', evidence=i)
    # 仅提示核实，不把资料年龄当作业务失效；没有日期就明确指出缺项。
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo('Asia/Shanghai')).date()
    days=max(1,int(spec.get('review_after_days',180)))
    for i,r in records.items():
        if r.get('knowledge_type')!='progress':continue
        stamp=r.get('document_generated_at')
        try:
            generated=datetime.fromisoformat(str(stamp)).date()
        except (TypeError,ValueError):
            report('进展资料生成时间待核实', 'warning', evidence=i)
            continue
        if (today-generated).days>days:
            report('进展资料较久未复核（不代表失效）', 'warning', evidence=i)
    # 缺口只能相对显式配置的业务预期发现，不能根据图谱稀疏度编造知识需求。
    for title in spec.get('expected_topics',[]):
        if title not in titles:
            report('缺少预期主题：'+title, 'warning', 'expected-'+sha256(title.encode()).hexdigest()[:16])
    for i in ids - connected:
        report('孤立主题（仅导航提示）', 'info', i)
    return validate_output(spec,dict(model_calls=0, findings=findings,
                errors=sum(f['severity'] == 'error' for f in findings)))


def lint_projection(book):
    """只检查过滤后的发布投影；撤回的结论与页面不进入报告。"""
    projected = dict(pages=[dict(p, links=[]) for p in book['pages']],
                     records={r['id']: r for p in book['pages'] for r in p['current']})
    by_id = {p['id']: p for p in projected['pages']}
    for edge in book['edges']:
        by_id[edge['src']]['links'].append(dict(target_id=edge['dst'], evidence_id=edge['evidence_id'], quote=edge['quote']))
    return lint_release(projected)


# 能力上限由宿主定义，配置只能收缩，不能扩权。
CAPABILITIES = {
    'ingest': {'llm_compile'},
    'query': {'read_index','read_pages','read_original_evidence'},
    'lint': {'read_pages','check_structure'},
}


def operation(name):
    if name not in CAPABILITIES:
        raise ValueError('未知 Wiki 操作')
    # JSON 是 YAML 子集；限定格式以避免隐式类型与任意对象加载。
    spec=json.loads((ROOT/'skills'/name/'manifest.yaml').read_text(encoding='utf-8'))
    if spec.get('id')!=name or spec.get('kind')!='handler' or not set(spec.get('allowed_tools',[]))<=CAPABILITIES[name]:
        raise ValueError('Wiki 操作声明越权或无效')
    if not spec.get('steps') or not spec.get('output_contract'):
        raise ValueError('Wiki 操作缺少步骤或输出契约')
    return spec


def require_capability(spec,tool):
    if tool not in spec['allowed_tools']:
        raise ValueError('Wiki 操作未授权该能力：'+tool)


def validate_output(spec,result):
    if any(k not in result for k in spec['output_contract']):
        raise ValueError('Wiki 操作输出不符合契约')
    return result
