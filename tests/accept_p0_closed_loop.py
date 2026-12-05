"""P0 演示闭环走查：上传→切分→激活→提问→修改预算→再问→取消激活。

三个通过点：
1) 更新后答案和 Wiki 都引用新金额；
2) 点击证据能在完整文档里定位原句（document_evidence before/passage/after）；
3) 取消激活后，旧结论与失去最后一项依据的关系都不再作为现行知识。

真实模型 + 真实 MySQL，业务数据在单事务内全部回滚；编译产物以内容寻址落盘，
指针回滚后不可达，不污染演示数据。报告写入 runs/p0-closed-loop.json。
"""
import json
from contextlib import ExitStack, nullcontext
from uuid import uuid4
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.controller.server import app
from app.store.mysql_client import connect, query


def run():
    report = []
    def step(name, **kw):
        report.append(dict(阶段=name, **kw))
        print(f"[{name}]", json.dumps(kw, ensure_ascii=False)[:300])

    with ExitStack() as stack:
        conn = connect()
        stack.callback(conn.close)
        stack.callback(conn.rollback)
        for module in ('app.store.mysql_client', 'app.service.knowledge_db',
                       'app.service.source_lifecycle', 'app.service.upload_service'):
            stack.enter_context(patch(module + '.mysql_conn', lambda *a, **kw: nullcontext(conn)))
        client = stack.enter_context(TestClient(app))
        sid = uuid4().hex[:6]
        project = 'proj_yi'
        space = 'space_yi'
        owner = 'u_li'      # 乙负责人：可激活/替换/取消激活
        asker = 'u_sun'     #乙成员：普通提问者
        title = f'演示投放预算决议{sid}'

        def post(path, user=owner, **body):
            r = client.post('/api/' + path, json=body, headers={'X-User-Id': user})
            assert r.status_code == 200, (path, r.status_code, r.text)
            return r.json()

        def patch_act(kid, active, replace=''):
            r = client.patch(f'/api/knowledge/{kid}/activation',
                             json={'active': active, 'replace_id': replace},
                             headers={'X-User-Id': owner})
            assert r.status_code == 200, (r.status_code, r.text)
            return r.json()

        def upload_doc(amount, doc_sid):
            # 有上下文：三节结构，预算数值在中间节，证据定位能给出明确的 before/after。
            content = (f'# {title}\n\n'
                       f'## 背景说明\n'
                       f'本决议依据年度渠道规划与上一季度投放复盘编制，经市场部与财务部联合评审形成。\n\n'
                       f'## 预算决议\n'
                       f'经项目组季度评审，{project}本年度渠道投放预算核定为 {amount} 万元，'
                       f'覆盖全年搜索与信息流投放，由市场部统一结算。\n\n'
                       f'## 归档要求\n'
                       f'补充条款：本条记录需经预算负责人复核后归档。')
            up = post('upload', owner, project=project, space_id=space, topic=title,
                      source_id=doc_sid, source_name=f'预算批复{sid}',
                      source_type='project_plan', knowledge_type='rule',
                      generated_at='2026-01-10T09:30:00', content=content)
            # 找到含预算数值的那块作为激活目标（标题节另起一块，预算在中间节）。
            def budget_kid():
                rows = query('SELECT id,content FROM knowledge_contents WHERE source_id=%s AND project_id=%s',
                             (doc_sid, project))
                return next((r['id'] for r in rows if str(amount) in r['content']), up['created'][0])
            up['budget_kid'] = budget_kid()
            return up

        def ask(question):
            return client.post('/api/chat',
                               json={'question': question, 'space_id': space, 'session_id': f'p0-{sid}'},
                               headers={'X-User-Id': asker}).json()

        def wiki_page():
            r = client.get(f'/api/wiki/{space}/pages', headers={'X-User-Id': asker})
            assert r.status_code == 200, r.text
            return r.json()

        def wiki_amounts(book):
            """当前 Wiki 所有结论+现行依据正文里出现的金额。"""
            texts = []
            for p in book['pages']:
                texts += [c['text'] for c in p.get('claims', [])]
                texts += [(r.get('content') or '') for r in p.get('current', [])]
            return ' '.join(texts)

        # --- 1. 上传 + 切分 ---
        first_sid = 'p0a-' + sid
        up1 = upload_doc(731, first_sid)
        assert up1['count'] >= 1 and not up1['active'], up1
        kid_old = up1['budget_kid']
        step('1上传切分', source_id=first_sid, 切块数=up1['count'], 预算块=kid_old,
             未激活=True, 块标题=[d['start'] for d in up1['detail']])

        # --- 2. 提问（未激活，不应命中）---
        q = f'{title}是多少'
        d0 = ask(q)
        assert kid_old not in (d0.get('evidence_ids') or []), d0
        step('2未激活提问', 问题=q, 回答=d0.get('reply', '')[:120], 命中未激活=False)

        # --- 3. 激活 ---
        patch_act(kid_old, True)
        d1 = ask(q)
        assert kid_old in (d1.get('evidence_ids') or []), d1
        assert '731' in d1.get('reply', ''), d1
        p1 = wiki_page()
        t1 = wiki_amounts(p1)
        assert '731' in t1, [p['title'] for p in p1['pages']]
        step('3激活后提问', 答案含旧金额='731' in d1['reply'], Wiki含旧金额='731' in t1,
             证据ID=kid_old, 后端=d1.get('backend'))

        # --- 证据定位原句（旧版）---
        rel1 = d1.get('wiki_releases', {}).get(space) if isinstance(d1.get('wiki_releases'), dict) else None
        ev_ok = None
        if rel1:
            r = client.get(f'/api/wiki/{space}/evidence/{kid_old}',
                           params={'release_id': rel1}, headers={'X-User-Id': asker})
            if r.status_code == 200:
                e = r.json()
                ev_ok = (e['passage'] and e['before'] is not None and e['after'] is not None)
        step('3b证据定位旧句', 发布号=str(rel1)[:10] if rel1 else None, 可定位=ev_ok)

        # --- 4. 修改预算：新文档 + 原子替换激活 ---
        second_sid = 'p0b-' + sid
        up2 = upload_doc(842, second_sid)
        kid_new = up2['budget_kid']
        from time import perf_counter
        _t0 = perf_counter()
        rep = patch_act(kid_new, True, replace=kid_old)
        publish_ms = round((perf_counter() - _t0) * 1000, 1)
        assert rep.get('active') is True, rep
        d2 = ask(q)
        assert kid_new in (d2.get('evidence_ids') or []), d2
        assert kid_old not in (d2.get('evidence_ids') or []), d2
        assert '842' in d2.get('reply', ''), d2
        assert '731' not in d2.get('reply', ''), d2
        p2 = wiki_page()
        t2 = wiki_amounts(p2)
        assert '842' in t2, t2[:200]
        assert '731' not in t2, t2[:200]
        step('4更新后提问', 答案含新金额='842' in d2['reply'], 答案含旧金额='731' in d2['reply'],
             Wiki含新金额='842' in t2, Wiki含旧金额='731' in t2, 新证据=kid_new,
             旧证据已退出=kid_old not in d2['evidence_ids'],
             发布耗时毫秒=publish_ms, 模型成本=rep.get('compile_cost'))

        # --- 4b. 证据定位新句（在完整文档里定位 842 那句）---
        rel2 = d2.get('wiki_releases', {}).get(space) if isinstance(d2.get('wiki_releases'), dict) else None
        assert rel2, d2.get('wiki_releases')
        r = client.get(f'/api/wiki/{space}/evidence/{kid_new}',
                       params={'release_id': rel2}, headers={'X-User-Id': asker})
        assert r.status_code == 200, (r.status_code, r.text)
        e = r.json()
        assert '842' in e['passage'], e
        assert e['before'] is not None and e['after'] is not None, e
        step('4b证据定位新句', passage=e['passage'][:100], 有上文=bool(e['before']),
             有下文=bool(e['after']), 发布号=str(rel2)[:10])

        # --- 5. 取消激活 ---
        patch_act(kid_new, False)
        d3 = ask(q)
        assert kid_new not in (d3.get('evidence_ids') or []), d3
        p3 = wiki_page()
        claims_now = wiki_amounts(p3)
        # 旧结论不再作为现行知识：Wiki 已无 842/731 的现行结论或依据
        assert '842' not in claims_now and '731' not in claims_now, claims_now[:200]
        # 失去最后一项依据的关系：现行 edges 中不再含该块作为 evidence
        edges_now = p3.get('edges') or []
        rel_left = [e for e in edges_now if kid_new in (e.get('evidence_ids') or []) or e.get('evidence_id') == kid_new]
        assert not rel_left, rel_left
        step('5取消激活', 答案不再引用=kid_new not in (d3.get('evidence_ids') or []),
             Wiki无新金额='842' not in claims_now, Wiki无旧金额='731' not in claims_now,
             关系退出=not rel_left, 现行边数=len(edges_now))

    result = dict(模式='真实模型+MySQL单事务回滚', 业务数据已回滚=True, 三个通过点=dict(
        更新后答案与Wiki引用新金额=any(s.get('阶段') == '4更新后提问' and s.get('答案含新金额') for s in report),
        证据可定位完整文档原句=any(s.get('阶段') == '4b证据定位新句' and '842' in s.get('passage', '') for s in report),
        取消激活后结论与关系退出=any(s.get('阶段') == '5取消激活' and s.get('关系退出') for s in report)),
        步骤=report)
    Path('runs').mkdir(exist_ok=True)
    Path('runs/p0-closed-loop.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\n=== 汇总 ===')
    print(json.dumps(result['三个通过点'], ensure_ascii=False, indent=2))
    assert all(result['三个通过点'].values()), result['三个通过点']


if __name__ == '__main__':
    run()
