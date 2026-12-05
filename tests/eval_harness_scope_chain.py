"""新旧 Harness 配对验收：真实 HTTP 与事务内 MySQL；发布使用确定性编译夹具。"""
import argparse
import hashlib
import json
from pathlib import Path
from uuid import uuid4
from tests.test_simple_knowledge import SimpleKnowledge
from app.config.settings import settings

SCENARIOS=[
    ('地域','星舟差旅住宿限额','境内','境外',315,728),
    ('渠道','青藤办理手续费','线上','线下',26,59),
]


def main(output):
    if output.exists():
        raise FileExistsError('不覆盖已有答卷，请另选文件')
    results=[]
    suite=SimpleKnowledge()
    try:
        suite.setUp()
        def ok(resp):
            resp.raise_for_status()
            return resp.json()
        for group,title,left,right,x,y in SCENARIOS:
            ids=[]
            def add(label,number):
                body=f'{label}：{title}为{number}元。'
                r=ok(suite.upload(topic=title,source_name=title+label,source_id=uuid4().hex,content=body))
                kid=r['created'][0]
                ok(suite.activate(kid))
                return kid
            ids=[add(left,x),add(right,y)]
            def ask(q,session):
                return ok(suite.post('chat','u_wang',space_id='space_jia',session_id=session,question=q))
            def record(name,resp,checks):
                results.append(dict(组=group,场景=name,问题=resp['question'],回答=resp['reply'],
                                    裁决=resp.get('verdict'),证据=resp['evidence_ids'],工具=[r['name'] for r in resp['tool_results']],
                                    后端=resp['backend'],断言=checks,通过=all(checks.values())))
            def factual(name,resp,n,i,other):
                record(name,resp,dict(直接回答=not resp['clarify_reason'],正确数值=str(n) in resp['reply'],
                    准确引用=i in resp['evidence_ids'] and i in resp['reply'],无旁项=str(other) not in resp['reply']))
            for _ in range(2):
                session=uuid4().hex
                first=ask(f'甲项目{title}是多少？',session)
                record('缺范围应追问',first,dict(可续办=first.get('verdict')=='awaiting_selection',
                    给出对象=left in first['reply'] and right in first['reply'],不误报冲突=first.get('verdict')!='conflict'))
                factual('短答续办',ask(right+'的',session),y,ids[1],x)
                factual('已给范围不追问',ask(f'甲项目{left}的{title}是多少？',uuid4().hex),x,ids[0],y)
            third=add(left,x+10)
            r=ask(f'甲项目{left}的{title}是多少？',uuid4().hex)
            record('同范围真冲突',r,dict(冲突=r.get('verdict')=='conflict',两处依据=ids[0] in r['reply'] and third in r['reply'],
                                      不引用另一范围=ids[1] not in r['evidence_ids']))
            ok(suite.activate(third,active=False))
            factual('停用冲突后恢复',ask(f'甲项目{left}的{title}是多少？',uuid4().hex),x,ids[0],y)
    finally:
        suite.doCleanups()
    output.write_text(json.dumps(dict(模型=settings.llm.model,温度=settings.llm.temperature,
        测试脚本摘要=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),结果=results),ensure_ascii=False,indent=2),encoding='utf8')
    print(sum(r['通过'] for r in results),'/',len(results))

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('output',type=Path)
    main(p.parse_args().output)
