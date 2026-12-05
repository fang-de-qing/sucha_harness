"""真实模型、真实 MySQL、事务回滚的 HTTP 全流程验收；仅使用合成业务资料。"""
import json
from pathlib import Path
from unittest.mock import patch
from tests.test_simple_knowledge import SimpleKnowledge
from app.service.llm_wiki_compiler import compile_book
from app.service import compiled_wiki as wiki
from app.config.settings import settings


def main():
    case=SimpleKnowledge()
    case.setUp()
    try:
        # 使用隔离的空发布基线，不将其他业务资料发送给编译模型。
        with patch.object(wiki,'snapshot',wraps=wiki.snapshot):
            old=case.upload(content=case.title+'为731万元。').json()['created'][0]
            from app.store.mysql_client import execute
            execute("UPDATE knowledge_contents SET active=0 WHERE project_id='proj_jia' AND id<>%s",(old,))
            execute("DELETE FROM wiki_release_heads WHERE space_id='space_jia'")
            hdr={'X-User-Id':'u_wang'}
            def visible():
                r=case.client.get('/api/wiki/space_jia/pages',headers=hdr);r.raise_for_status();return r.json()
            def chat(amount,expected):
                d=case.post('chat','u_wang',question=case.title+'是多少？').json()
                assert expected in d['evidence_ids'] and amount in d['reply'],d
                return {k:d[k] for k in ['backend','retrieval_backend','evidence_ids','wiki_releases','reply']}
            with patch.object(wiki,'compile_book',compile_book):
                assert visible()['pages']==[]
                case.activate(old).raise_for_status()
                first=visible()
                a=chat('731',old)
                new=case.upload(source_id=case.sid+'-new',content=case.title+'为842万元。').json()['created'][0]
                draft=case.post('knowledge/'+new+'/activation-preview',active=True,replace_id=old).json()
                from app.service.knowledge_db import load_pending_related
                pending=lambda: {r['id']:r for r in load_pending_related('u_wang','proj_jia',case.title)}
                assert new in pending() and pending()[new]['status']=='pending'
                assert visible()['release_id']==first['release_id']
                case.post('wiki/space_jia/publish',draft_id=draft['draft_id']).raise_for_status()
                assert new not in pending() and pending()[old]['replaced_by']==new
                second=visible()
                b=chat('842',new)
                assert old not in b['evidence_ids']
                resp=case.post('knowledge/withdraw',space_id='space_jia',source_id=case.sid+'-new')
                resp.raise_for_status()
                assert visible()['pages']==[]
                result=dict(模型=settings.llm.model,版本一=first['release_id'],版本二=second['release_id'],
                           预览期候选可见=True,替换关系已核对=True,首答=a,复答=b,撤回后主题数=0,业务写入='回滚')
                Path('runs/wiki-atomic-live.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
                print('真实编译、发布、问答、更新与撤回通过')
    finally:
        case.doCleanups()

if __name__=='__main__':main()
