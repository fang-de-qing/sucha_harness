"""治理规则、增量迁移与授权地图的离线验收。"""
import asyncio
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from app.service.wiki_governance import load_policy, lint_release
from app.service.wiki_manifest import prepare
from app.service.wiki_reader import markdown_view
from app.service.compiled_wiki import overlay


class GovernanceTests(TestCase):
    def test_daily_pruning_never_migrates_legacy_facts_or_calls_model(self):
        async def run():
            from scripts.migrate_active_wiki import quoted_pages
            rows=[dict(id=str(i),space_id='甲',topic='预算'+str(i),content='原文'+str(i)) for i in range(2)]
            first=await prepare('甲',rows,None,quoted_pages,Path('.'))
            first.pop('compilation_policies')
            first['governance']={}
            async def forbidden(*args):
                raise AssertionError('取消激活不可触发模型或规则迁移')
            pruned=await prepare('甲',rows[:1],first,forbidden,Path('.'),migrate_policy=False)
            self.assertEqual(pruned['compile_cost']['model_calls'],0)
            self.assertEqual(pruned['compilation_policies'],{'0':'legacy'})
            self.assertEqual(pruned['policy_migration_pending'],1)
            self.assertEqual(pruned['removed'],['1'])
        asyncio.run(run())

    def test_manifests_cannot_expand_host_capabilities(self):
        import json
        from app.service.wiki_governance import operation
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);path=root/'skills'/'query';path.mkdir(parents=True)
            (path/'manifest.yaml').write_text(json.dumps(dict(id='query',kind='handler',
                allowed_tools=['shell'],steps=['越权执行'],output_contract=['result'])),encoding='utf-8')
            with patch('app.service.wiki_governance.ROOT',root):
                with self.assertRaisesRegex(ValueError,'越权'):
                    operation('query')

    def test_immutable_markdown_cannot_be_silently_overwritten(self):
        from app.service.wiki_artifacts import persist,checksums
        book=dict(pages=[],added=['正式证据'],changed=[],removed=[],parent=None)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);persist(book,root)
            self.assertEqual(set(checksums(book)),{'index.md','changes.md'})
            (root/'index.md').write_text('篡改',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'损坏'):
                persist(book,root)

    def test_policy_is_external_and_auditable(self):
        policy = load_policy()
        self.assertEqual(len(policy['digest']), 64)
        self.assertIn('待激活', policy['prompt'])
        self.assertIn('仅输出JSON', policy['prompt'])

    def test_policy_change_recompiles_but_unchanged_policy_reuses(self):
        async def run():
            calls = []
            async def compiler(space, rows, directory):
                calls.extend(r['id'] for r in rows)
                return dict(pages=[dict(title=r['topic'], claims=[dict(text=r['content'],
                            evidence_ids=[r['id']])], links=[]) for r in rows])
            rows = [dict(id='一', space_id='甲', topic='预算', content='预算原文')]
            first = await prepare('甲', rows, None, compiler, Path('.'))
            calls.clear()
            await prepare('甲', rows, first, compiler, Path('.'))
            self.assertEqual(calls, [])
            policy = dict(load_policy(), digest='新规则摘要',compile_digest='新编译规则摘要')
            with patch('app.service.wiki_governance.load_policy', return_value=policy):
                second = await prepare('甲', rows, first, compiler, Path('.'))
            self.assertEqual(calls, ['一'])
            self.assertEqual(second['governance']['digest'], '新规则摘要')
        asyncio.run(run())

    def test_lint_reports_structural_facts_without_semantic_claims(self):
        result = lint_release(dict(records={'一': dict(content='原文')}, pages=[dict(
            id='预算', title='预算', claims=[dict(text='捏造', evidence_ids=['一'])], links=[])]))
        self.assertEqual(result['model_calls'], 0)
        self.assertEqual(result['errors'], 1)
        self.assertEqual({f['code'] for f in result['findings']}, {'引用失效', '孤立主题（仅导航提示）'})

    def test_map_only_contains_visible_projection_and_persists(self):
        book = dict(pages=[dict(id='主题', title='预算', claims=[dict(text='预算原文', evidence_ids=['一'])],
                                  current=[dict(id='一', source_id='来源')])], edges=[])
        with tempfile.TemporaryDirectory() as temp:
            markdown_view(book, Path(temp), read_files=True)
            indexes = list(Path(temp).glob('*/index.md'))
            self.assertEqual(len(indexes), 1)
            self.assertIn('预算', indexes[0].read_text(encoding='utf-8'))
            self.assertEqual(book['index']['entries'][0]['id'], '主题')
            empty = dict(pages=[], edges=[])
            markdown_view(empty, Path(temp))
            self.assertNotIn('预算', empty['index']['markdown'])
