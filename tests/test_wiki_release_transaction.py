"""真实 MySQL 事务内验证发布流程；模型替身仅负责确定性摘录，不持久写入业务库。"""
import asyncio
from contextlib import ExitStack, nullcontext
from pathlib import Path
import tempfile
from uuid import uuid4
from unittest import TestCase
from unittest.mock import patch
from app.service import compiled_wiki as wiki
from app.service.knowledge_db import load_retrievable_items
from app.service.source_lifecycle import withdraw_by_revision
from app.service.member_service import ApiError
from app.store.mysql_client import connect


class ReleaseTransaction(TestCase):
    def test_release_and_revocation(self):
        conn=connect()
        with ExitStack() as stack:
            stack.callback(conn.close)
            stack.callback(conn.rollback)
            for m in ('app.store.mysql_client','app.service.knowledge_db','app.service.source_lifecycle','app.service.wiki_release_store'):
                stack.enter_context(patch(m+'.mysql_conn',lambda *a,**kw:nullcontext(conn)))
            stack.enter_context(patch('app.service.source_lifecycle.source_lock',lambda *a:nullcontext()))
            stack.enter_context(patch.object(wiki,'ROOT',Path(stack.enter_context(tempfile.TemporaryDirectory()))))
            token=uuid4().hex[:10];project='proj_'+token;space='space_'+token
            owner='owner'+token;member='reader'+token;sid='source'+token;kid='K'+token
            stack.enter_context(patch.object(wiki,'resolve_space',return_value=({},project)))
            stack.enter_context(patch('app.service.source_lifecycle.resolve_space',return_value=({},project)))
            async def compiler(s,rs,d):
                return dict(pages=[dict(title=r['topic'],claims=[dict(text=r['content'],evidence_ids=[r['id']])],links=[]) for r in rs])
            stack.enter_context(patch.object(wiki,'compile_book',compiler))
            with conn.cursor() as cur:
                for u,role in ((owner,'owner'),(member,'member')):
                    cur.execute('INSERT INTO project_members(project_id,user_id,role,created_by) VALUES(%s,%s,%s,%s)',(project,u,role,owner))
                cur.execute("INSERT INTO source_documents(source_id,name,source_type,content) VALUES(%s,'限额','project_plan','731')",(sid,))
                cur.execute("INSERT INTO knowledge_contents(id,title,content,type,project_id,source_id,active) VALUES(%s,'限额','731','rule',%s,%s,1)",(kid,project,sid))
            def build():return asyncio.run(wiki.draft(owner,space))
            def values():return [r['content'] for r in load_retrievable_items(member)]
            first=build()
            self.assertEqual(values(),[])
            with self.assertRaises(ApiError):wiki.publish(member,space,first['draft_id'])
            wiki.publish(owner,space,first['draft_id'])
            self.assertEqual(values(),['731'])
            stale=build()
            with conn.cursor() as cur:
                cur.execute("UPDATE knowledge_contents SET content='842' WHERE id=%s",(kid,))
            with self.assertRaises(ApiError):wiki.publish(owner,space,stale['draft_id'])
            self.assertEqual(values(),['731'])
            with patch.object(wiki,'compile_book',side_effect=RuntimeError('测试模型中断')):
                with self.assertRaisesRegex(RuntimeError,'中断'):
                    build()
            self.assertEqual(values(),['731'])
            second=build()
            wiki.publish(owner,space,second['draft_id'])
            self.assertEqual(values(),['842'])
            withdraw_by_revision(operator_id=owner,space_id=space,revision_id=sid)
            self.assertEqual(values(),[])
            wiki.rollback(owner,space,second['draft_id'])
            self.assertEqual(values(),[])
