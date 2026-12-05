"""100 条同主题基线：真实数据库事务、真实模型、单块加入／替换／取消／缓存重激活。"""
import json
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from app.config.settings import settings
from app.service import compiled_wiki as wiki, llm_wiki_compiler as compiler
from app.store import mysql_client as db
from tests.test_simple_knowledge import SimpleKnowledge


def main():
    case=SimpleKnowledge();case.setUp()
    try:
        space='space_jia';source=case.sid;ids=[source[-12:]+str(i) for i in range(100)]
        lines=['第'+str(i)+'号预算上限为'+str(100+i)+'万元。' for i in range(100)]
        with db.mysql_conn() as conn,conn.cursor() as cur:
            cur.execute("UPDATE knowledge_contents SET active=0 WHERE project_id='proj_jia'")
            cur.execute("DELETE FROM wiki_release_heads WHERE space_id=%s",(space,))
            cur.execute("INSERT INTO source_documents(source_id,name,source_type,content) VALUES(%s,'合成验收','project_plan',%s)",(source,''.join(lines)))
            offset=0
            for i,line in enumerate(lines):
                cur.execute("INSERT INTO knowledge_contents(id,title,content,type,project_id,source_id,active,`start`,`end`) VALUES(%s,%s,%s,'rule','proj_jia',%s,1,%s,%s)",(ids[i],case.title,line,source,offset,offset+len(line)));offset+=len(line)
        case.release()
        base=wiki.read(space,wiki.store.head(space))
        assert len(base['records'])==100 and len(base['pages'])==1
        model=compiler.complete;calls=[];report=[]
        async def counted(system,payload):
            calls.append([r['id'] for r in json.loads(payload)])
            return await model(system,payload)
        def measure(label,kid,active,expected,replace=''):
            calls.clear();start=perf_counter()
            response=case.activate(kid,active=active,replace_id=replace);response.raise_for_status()
            ms=round((perf_counter()-start)*1000)
            version=response.json()['release_id'];book=wiki.read(space,version)
            artifact=wiki.folder(space)/'versions'/(version+'.json')
            written=json.loads(artifact.read_text(encoding='utf-8'))
            assert written.get('format')=='wiki-delta-1',written.keys()
            assert set(book['records'])==set(book['coverage'])==expected
            assert all(i==kid for batch in calls for i in batch)
            assert len(calls)==book['compile_cost']['model_calls']
            assert (not active and not calls) or active
            assert len(book['pages'])==1,'同一业务主题不应重复成页'
            report.append(dict(操作=label,版本内分块=len(expected),模型请求=len(calls),
                送模分块次数=sum(map(len,calls)),缓存命中=book['compile_cost']['cache_hits'],
                发布文件字节=artifact.stat().st_size,同版完整序列化字节=len(json.dumps(book,ensure_ascii=False,indent=2).encode()),
                接口耗时毫秒=ms))
        new=case.upload(source_id=source+'n',content='新增预算上限为731万元。').json()['created'][0]
        later=case.upload(source_id=source+'r',content='修订预算上限为842万元。').json()['created'][0]
        with patch.object(wiki,'compile_book',compiler.compile_book),patch.object(compiler,'complete',counted):
            measure('热门主题新增',new,True,set(ids)|{new})
            measure('同主题替换',later,True,set(ids)|{later},new)
            measure('取消激活',later,False,set(ids))
            measure('相同内容重新激活',later,True,set(ids)|{later})
            assert report[-1]['模型请求']==0 and report[-1]['缓存命中']==1
            measure('再次取消',later,False,set(ids))
            head=wiki.store.head(space);calls.clear()
            case.post('knowledge/'+later+'/decision',approve=False).raise_for_status()
            assert not calls and head==wiki.store.head(space)
            assert not db.query('SELECT id FROM knowledge_contents WHERE id=%s',(later,))
            report.append(dict(操作='删除已取消的候选',模型请求=0,发布文件字节=0))
        out=dict(模型=settings.llm.model,基线='100 条合成 RS，单一业务主题，原文投影初始化；非全量模型基准',
                 测量=report,业务事务='回滚，验收版本文件在临时目录')
        Path('runs/wiki-incremental-live.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False))
    finally:case.doCleanups()

if __name__=='__main__':main()
