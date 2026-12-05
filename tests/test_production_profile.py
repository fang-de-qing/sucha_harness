"""部署边界验收：身份、资源预算、上下文隔离和观测保密。"""
import asyncio,hashlib,json,os,tempfile,unittest,secrets,time
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.controller.production import app,Limits,BODY_LIMIT,principals,SLOTS
from app.service import session_store as store
from app.service.telemetry import measure,summary,event


class Profile(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.token=secrets.token_urlsafe(32)
        path=Path(tmp.name)/'principals';path.write_text(json.dumps({hashlib.sha256(self.token.encode()).hexdigest():'u_chen'}))
        env=patch.dict(os.environ,AGENT_PRINCIPALS_FILE=str(path));env.start();self.addCleanup(env.stop)
        self.c=TestClient(app);self.c.__enter__();self.addCleanup(self.c.__exit__,None,None,None)
        self.h={'Authorization':'Bearer '+self.token}

    def test_令牌不可伪装且接口收敛(self):
        self.assertEqual(self.c.get('/api/spaces').status_code,401)
        self.assertEqual(self.c.get('/api/spaces',headers={'Authorization':'Bearer bad'}).status_code,401)
        self.assertEqual(self.c.get('/api/spaces',headers={**self.h,'X-User-Id':'u_wang'}).status_code,403)
        self.assertEqual(self.c.get('/api/meta',headers=self.h).status_code,404)
        self.assertEqual(self.c.post('/api/upload',headers=self.h).status_code,404)
        with patch('app.service.space_service.list_spaces_for_user',side_effect=lambda u:[u]):
            self.assertEqual(self.c.get('/api/spaces',headers=self.h).json()['spaces'],['u_chen'])

    def test_请求大小按字节限制(self):
        self.assertEqual(self.c.post('/api/chat',headers=self.h,content=b'1'*(BODY_LIMIT+1)).status_code,413)

    def test_日志与客户端不含敏感原文(self):
        async def fake(dto,x_user_id):
            event('llm',time.perf_counter(),True,{'prompt_tokens':7,'completion_tokens':3})
            return dict(reply='已处理',trace_path='本地主机目录',tool_results=[{'私密':'内部参数'}])
        with patch('app.controller.server.chat',side_effect=fake),self.assertLogs('uvicorn.error',level='INFO') as logs:
            r=self.c.post('/api/chat',headers=self.h,json={'question':'商业机密正文','space_id':'甲'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json(),{'reply':'已处理'})
        line=''.join(logs.output)
        self.assertIn(r.headers['x-trace-id'],line)
        for secret in (self.token,'商业机密正文','内部参数','本地主机目录'):self.assertNotIn(secret,line)

    def test_配置错误拒绝启动(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'broken';p.write_text('{}')
            with self.assertRaises(ValueError):principals(p)


class RuntimeIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_并发预算归还(self):
        entered=asyncio.Event();release=asyncio.Event();count=0;statuses=[]
        async def downstream(*unused):
            nonlocal count
            count+=1
            if count==SLOTS:entered.set()
            await release.wait()
        async def rx():return {'type':'http.request','body':b''}
        async def tx(message):
            if 'status' in message:statuses.append(message['status'])
        mid=Limits(downstream);scope=dict(type='http',path='/livez',headers=[])
        tasks=[asyncio.create_task(mid(scope,rx,tx)) for _ in range(SLOTS)]
        await asyncio.wait_for(entered.wait(),2)
        await mid(scope,rx,tx);self.assertEqual(statuses,[429])
        release.set();await asyncio.gather(*tasks)
        await mid(scope,rx,tx);self.assertEqual(count,SLOTS+1)

    async def test_并发轨迹不串(self):
        async def one(n):
            with measure() as m:
                await asyncio.sleep(0)
                event('llm',time.perf_counter(),True,{'prompt_tokens':n,'completion_tokens':1})
                return summary(m)
        a,b=await asyncio.gather(one(2),one(9))
        self.assertNotEqual(a['trace_id'],b['trace_id'])
        self.assertEqual([a['prompt_tokens'],b['prompt_tokens']],[2,9])

    def test_上下文容量过期空间隔离(self):
        with patch.object(store,'_SESSIONS',{}),patch.object(store,'MAX_SESSIONS',3):
            for i in range(4):store.exchange_prompt(('qa','人','甲',str(i)),dict(options=['预算']))
            self.assertEqual(len(store._SESSIONS),3)
            self.assertIsNone(store.exchange_prompt(('qa','人','甲','0')))
            self.assertIsNone(store.exchange_prompt(('qa','人','乙','3')))
            with patch('app.service.session_store.time.time',return_value=time.time()+3601):
                self.assertIsNone(store.exchange_prompt(('qa','人','甲','3')))
