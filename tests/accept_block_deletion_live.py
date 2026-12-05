"""真实 MySQL + 测试替身编译：A/B 两条并存 → 取消 A → 删除 A → 回滚不复活。
业务写入统一回滚；结果写入 runs/wiki-deletion-live.json。
"""
import json
import shutil
import sys
import tempfile
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from app.controller.server import app
from app.store.mysql_client import connect, query
from app.service import compiled_wiki as wiki
from scripts.migrate_active_wiki import quoted_pages


def main():
    report = dict(验收='分块级激活/取消激活/删除/回滚', 模型='测试替身（编译确定性）', 数据库='真实 MySQL（事务回滚）',
                  检查=[], 通过=True)
    with ExitStack() as stack:
        conn = connect()
        stack.callback(conn.close)
        stack.callback(conn.rollback)
        for module in ('app.store.mysql_client', 'app.service.knowledge_db',
                       'app.service.source_lifecycle', 'app.service.upload_service',
                       'app.service.wiki_release_store', 'app.service.wiki_deletion'):
            stack.enter_context(patch(module + '.mysql_conn', lambda *a, **kw: nullcontext(conn)))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for space in ('space_jia', 'space_yi', 'space_team_public', 'space_bing'):
            current = wiki.store.head(space)
            if current:
                src = wiki.folder(space) / 'versions' / (current + '.json')
                dst = root / src.relative_to(wiki.ROOT)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
        stack.enter_context(patch.object(wiki, 'ROOT', root))
        stack.enter_context(patch.object(wiki, 'compile_book', quoted_pages))
        client = stack.enter_context(TestClient(app))

        sid = 'live-' + uuid4().hex[:10]
        title = '霜桥验收' + uuid4().hex[:6]
        headers = {'X-User-Id': 'u_zhang'}
        up = client.post('/api/upload', headers=headers, json=dict(
            project='proj_jia', topic=title, source_id=sid, source_name='霜桥通知',
            source_type='project_plan', knowledge_type='rule',
            content='## 预算\n' + title + '上限842万元。\n## 进度\n12月15日启动。',
            generated_at='2024-03-10T09:30:00'))
        assert up.status_code == 200, up.text
        kids = up.json()['created']
        assert len(kids) >= 2, kids
        a, b = kids[0], kids[1]

        def state():
            rows = {r['id']: r for r in query(
                'SELECT id,active,replaced_by FROM knowledge_contents WHERE id IN %s', ((a, b),))}
            return {k: (bool(v['active']), v['replaced_by']) for k, v in rows.items()}

        def published_ids():
            from app.service.knowledge_db import load_retrievable_items
            return {x['id'] for x in load_retrievable_items('u_wang')}

        # 1. 独立激活 A、B，同标题不隐式替换
        for kid in (a, b):
            r = client.patch('/api/knowledge/' + kid + '/activation',
                             headers=headers, json=dict(active=True))
            assert r.status_code == 200, r.text
        s1 = state()
        assert s1[a][0] and s1[b][0] and s1[a][1] is None and s1[b][1] is None, s1
        report['检查'].append(dict(项='同标题 A/B 独立激活并存', 通过=True, 状态=s1))

        # 2. 取消激活 A：A 退出正式依据，B 不变
        head_before = wiki.store.head('space_jia')
        r = client.patch('/api/knowledge/' + a + '/activation',
                         headers=headers, json=dict(active=False))
        assert r.status_code == 200, r.text
        ids2 = published_ids()
        s2 = state()
        assert a not in ids2 and b in ids2, (ids2, s2)
        assert not s2[a][0] and s2[b][0], s2
        report['检查'].append(dict(项='取消 A 后 A 不再引用、B 不变', 通过=True,
                                   发布含A=a in ids2, 发布含B=b in ids2))

        # 3. 删除未激活 A：来源与 B 保留，删除屏障生效
        r = client.post('/api/knowledge/' + a + '/decision',
                        headers=headers, json=dict(approve=False))
        assert r.status_code == 200, r.text
        assert not r.json()['source_deleted']
        assert query('SELECT source_id FROM source_documents WHERE source_id=%s', (sid,))
        assert query('SELECT id FROM knowledge_contents WHERE id=%s', (b,))
        from app.service.wiki_release_store import deleted
        assert a in deleted('space_jia')
        report['检查'].append(dict(项='删除 A 保留来源与 B、写入删除屏障', 通过=True,
                                   来源保留=True, B保留=True))

        # 4. 回滚到含 A 的旧版必须被拒绝
        head_current = wiki.store.head('space_jia')
        r = client.post('/api/wiki/space_jia/rollback', headers=headers,
                        json=dict(release_id=head_current))
        assert r.status_code == 409, (r.status_code, r.text)
        assert '已删除' in r.json().get('error', '')
        assert wiki.store.head('space_jia') == head_current
        report['检查'].append(dict(项='删除后回滚不复活 A', 通过=True, 响应=r.json()))

    Path('runs').mkdir(exist_ok=True)
    Path('runs/wiki-deletion-live.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(通过=report['通过'], 检查数=len(report['检查'])), ensure_ascii=False))
    for item in report['检查']:
        print(' -', item['项'], '通过' if item['通过'] else '失败')


if __name__ == '__main__':
    main()
