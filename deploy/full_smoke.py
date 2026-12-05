"""在专属内部网络创建临时 MySQL 与问答服务，验证从未就绪到真实引用与轨迹关联。"""
import hashlib,json,os,secrets,subprocess,sys,tempfile,time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.migrate import SCHEMA_SQL

def main():
    token=secrets.token_urlsafe(32);passwd=secrets.token_hex(20);admin=secrets.token_hex(20)
    name='wiki-accept-'+secrets.token_hex(4)
    with tempfile.TemporaryDirectory() as work:
        tmp=Path(work);(tmp/'tokens').write_text(json.dumps({hashlib.sha256(token.encode()).hexdigest():'member'}))
        override=tmp/'db.yml'
        override.write_text('services:\n  evaldb:\n    image: mysql:8.0\n    command: ["--default-authentication-plugin=mysql_native_password"]\n    environment:\n      MYSQL_DATABASE: lab\n      MYSQL_USER: agent\n      MYSQL_PASSWORD: '+passwd+'\n      MYSQL_ROOT_PASSWORD: '+admin+'\n    networks: [sandbox]\n',encoding='utf8')
        envfile=tmp/'empty';envfile.touch()
        env=dict(os.environ,MYSQL__DSN='mysql://agent:'+passwd+'@evaldb:3306/lab',DEMO_DB='lab',
                 LLM__API_KEY='',LLM__BASE_URL='',LLM__MODEL='',AGENT_PRINCIPALS_FILE=str(tmp/'tokens'))
        cmd=['docker','compose','--env-file',str(envfile),'-p',name,'-f',str(ROOT/'deploy/compose.yml'),'-f',str(override)]
        def dc(*args,data=None):
            result=subprocess.run(cmd+list(args),input=data,encoding='utf8',text=True,capture_output=True,env=env)
            if result.returncode:raise RuntimeError(result.stderr[-1500:].replace(passwd,'***').replace(admin,'***'))
            return result.stdout.strip()
        try:
            dc('up','--no-build','-d')
            for _ in range(60):
                try:
                    dc('exec','-T','evaldb','sh','-c','MYSQL_PWD="$MYSQL_PASSWORD" mysql -uagent lab -e "select 1"')
                    break
                except RuntimeError:time.sleep(1)
            seed=";\n".join(SCHEMA_SQL)+""";
INSERT INTO project_members(project_id,user_id,role,created_by) VALUES ('proj_jia','member','member','验收'),('proj_jia','owner','owner','验收'),('proj_yi','other','owner','验收');
INSERT INTO source_documents(source_id,name,source_type,content) VALUES ('s','验收原件','project_plan','验收采购额度为37万元。');
INSERT INTO knowledge_contents(id,title,content,type,project_id,source_id,active) VALUES ('proof','验收采购额度','验收采购额度为37万元。','rule','proj_jia','s',1);
"""
            dc('exec','-T','evaldb','sh','-c','MYSQL_PWD="$MYSQL_PASSWORD" mysql --default-character-set=utf8mb4 -uagent lab',data=seed)
            publish="""import asyncio
from app.service import compiled_wiki as w
from pathlib import Path
async def quote(s,rows,d):
    return dict(pages=[dict(title=r['topic'],claims=[dict(text=r['content'],evidence_ids=[r['id']])],links=[]) for r in rows])
s='space_jia';rows=w.snapshot('owner',s);d=asyncio.run(w.prepare(s,rows,None,quote,Path('/tmp')))
d['fingerprint']=w.digest(rows);w.save_draft(s,d);w.publish('owner',s,d['draft_id'])"""
            dc('exec','-T','harness','python','-c',publish)
            probe="""import urllib.request,urllib.error,json,sys,pathlib
token=sys.stdin.read()
def req(path,body=None):
    data=json.dumps(body).encode() if body else None
    r=urllib.request.urlopen(urllib.request.Request('http://localhost:8765'+path,data=data,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'}))
    return json.load(r),r.headers.get('X-Trace-Id')
ready,_=req('/readyz')
d,trace=req('/api/chat',{'space_id':'space_jia','question':'甲项目验收采购额度是多少？','session_id':'sandbox'})
try:req('/api/chat',{'space_id':'space_yi','question':'额度是多少？'})
except urllib.error.HTTPError as e:denied=e.code
m=next(obj['metrics'] for p in pathlib.Path('runs/traces').glob('*.json') if (obj:=json.loads(p.read_text()))['metrics'].get('trace_id')==trace)
assert ready['status']=='ready' and '37' in d['reply'] and 'proof' in d['evidence_ids'] and denied==403 and m['tool_calls']>=1
assert 'tool_results' not in d and 'trace_path' not in d
print(json.dumps(dict(ready=ready,trace=trace,tool_calls=m['tool_calls'],latency_ms=m['duration_ms'],citations=d['evidence_ids'],forbidden=denied,reply=d['reply']),ensure_ascii=False))"""
            result=json.loads(dc('exec','-T','harness','python','-c',probe,data=token))
            result['app_hash']=dc('exec','-T','harness','python','-c','from app.config.provenance import fingerprint;print(fingerprint())')
            result['image']=subprocess.check_output(['docker','inspect','--format','{{.Image}}',dc('ps','-q','harness')],text=True).strip()
            (ROOT/'runs/production-ready-smoke.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
            print(result)
        finally:dc('down','--volumes')
if __name__=='__main__':main()
