"""独立临时 Compose 项目验收：不挂业务数据、不传正式令牌，结束仅清除此项目。"""
import hashlib,json,os,secrets,subprocess,tempfile,time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def main():
    token=secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as tmp:
        secret=Path(tmp)/'principals.json'
        secret.write_text(json.dumps({hashlib.sha256(token.encode()).hexdigest():'test_member'}),encoding='utf8')
        env=dict(os.environ,AGENT_PRINCIPALS_FILE=str(secret),MYSQL__DSN='',LLM__BASE_URL='',LLM__API_KEY='',LLM__MODEL='')
        envfile=Path(tmp)/'empty.env';envfile.write_text('',encoding='utf8')
        name='harness-check-'+secrets.token_hex(4)
        args=['docker','compose','--env-file',str(envfile),'-p',name,'-f',str(ROOT/'deploy/compose.yml')]
        def call(cmd,data=None):
            return subprocess.run(cmd,env=env,input=data,text=True,encoding='utf8',capture_output=True,check=True).stdout.strip()
        def dc(*cmd,data=None):return call(args+list(cmd),data)
        try:
            dc('up','-d','--no-build')
            cid=dc('ps','-q','harness')
            for _ in range(35):
                if call(['docker','inspect','--format','{{.State.Health.Status}}',cid])=='healthy':break
                time.sleep(1)
            spec=json.loads(call(['docker','inspect',cid]))[0];host=spec['HostConfig']
            assert spec['State']['Health']['Status']=='healthy'
            net=next(iter(spec['NetworkSettings']['Networks']))
            assert json.loads(call(['docker','network','inspect',net]))[0]['Internal']
            probe="""import os,sys,json,urllib.request,urllib.error
token=sys.stdin.read()
def check(path,headers=None):
    try:return urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8765'+path,headers=headers or {}),timeout=4).status
    except urllib.error.HTTPError as e:return e.code
print(json.dumps(dict(uid=os.getuid(),live=check('/livez'),ready=check('/readyz'),anonymous=check('/api/spaces'),spoof=check('/api/spaces',{'X-User-Id':'owner'}),admin=check('/api/meta',{'Authorization':'Bearer '+token}),root_writable=os.access('/srv/wiki/app',os.W_OK))))"""
            actual=json.loads(dc('exec','-T','harness','python','-c',probe,data=token))
            assert actual==dict(uid=10001,live=200,ready=503,anonymous=401,spoof=403,admin=404,root_writable=False),actual
            assert host['ReadonlyRootfs'] and host['PidsLimit']==96 and host['Memory']==512*1024**2 and host['NanoCpus']==10**9
            assert 'ALL' in host['CapDrop'] and any('no-new-privileges' in x for x in host['SecurityOpt'])
            report=dict(实例=actual,镜像=spec['Image'],只读根=True,内部网络=True,全部能力移除=True,
                        禁止提权=True,进程上限=host['PidsLimit'],内存MiB=host['Memory']//2**20,CPU配额=1)
            (ROOT/'runs/production-container.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
            print(json.dumps(report,ensure_ascii=False))
        finally:
            dc('down','--volumes')
if __name__=='__main__':main()
