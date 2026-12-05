"""D：真实双轮验收（隔离 MySQL + 生产 HTTP 入口），禁止从标准答案反向写入会话。

纪律：
- 独立 compose 栈 + 独立数据卷 + 随机令牌/密码；不连生产库、不挂生产卷。
- 直接 SQL 导入 sources.json 的切片（枚举 meeting_minutes→meeting_note），
  再逐条走真实 activate_now（编译 + 原子发布），不 patch 权限/发布/会话。
- 第一轮候选来自真实 source_lookup；第二轮"第二个"只继承第一轮实际留下的
  pending 选项，由服务端按实际第二项裁决，不经 exchange_prompt 注入答案。
- 从真实 trace 文件读候选与工具路径；HTTP 响应只取生产入口白名单字段。

用法：.venv/Scripts/python.exe -B tests/accept_harness_v2_http.py [--out PATH]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.migrate import SCHEMA_SQL

FIX = ROOT / "tests" / "fixtures" / "harness_v2" / "sources.json"
DEFAULT_OUT = ROOT / "runs" / "handoff-20261204-2154" / "02-http-dual-turn.json"
TYPE_MAP = {"meeting_minutes": "meeting_note", "draft": "project_plan",
            "registry": "project_plan", "rule": "project_plan"}
BASE = "http://localhost:18776"


def _compose_cmd(prefix, compose_file, env_file):
    return ["docker", "compose", "--env-file", str(env_file), "-p", prefix,
            "-f", str(ROOT / "deploy" / "compose.yml"), "-f", str(compose_file)]


def _dc(cmd, *args, data=None, env=None):
    r = subprocess.run(cmd + list(args), input=data, encoding="utf-8", text=True,
                       capture_output=True, env=env, cwd=str(ROOT))
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout)[-2000:])
    return r.stdout.strip()


_PROBE = r'''
import json,sys,urllib.request,urllib.error
path,body,token=sys.argv[1],sys.argv[2],sys.argv[3]
data=body.encode() if body else None
headers={"Content-Type":"application/json"}
if token:headers["Authorization"]="Bearer "+token
req=urllib.request.Request("http://127.0.0.1:8765"+path,data=data,headers=headers)
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(req,timeout=30) as r:
        print(json.dumps(dict(ok=True,status=r.status,trace=r.headers.get("x-trace-id",""),
                              body=json.loads(r.read().decode())),ensure_ascii=False))
except urllib.error.HTTPError as e:
    print(json.dumps(dict(ok=False,status=e.code,body=e.read().decode()[:300]),ensure_ascii=False))
'''


def _req(cmd, path, body=None, token="", env=None):
    """通过容器内真实 HTTP 入口发请求（生产 uvicorn 入口，不 patch 任何层）。"""
    raw = _dc(cmd, "exec", "-T", "harness", "python", "-c", _PROBE,
              path, json.dumps(body, ensure_ascii=False) if body is not None else "",
              token or "", env=env)
    obj = json.loads(raw.strip().splitlines()[-1])
    if not obj.get("ok") or not 200 <= obj.get("status", 0) < 300:
        raise RuntimeError(f"验收接口 {path} 返回非成功状态：{obj.get('status')}")
    return (obj.get("body") or {}), obj.get("trace", "")


_TRACE_PROBE = r'''
import json,sys,pathlib
tid=sys.argv[1]
for p in pathlib.Path("runs/traces").glob("*.json"):
    try: o=json.loads(p.read_text(encoding="utf-8"))
    except Exception: continue
    if o.get("run_id")==tid or (o.get("metrics") or {}).get("trace_id")==tid:
        print(json.dumps(o,ensure_ascii=False));break
'''

def _trace(cmd, trace_id, env=None):
    if not trace_id:
        return {}
    raw = _dc(cmd, "exec", "-T", "harness", "python", "-c", _TRACE_PROBE, trace_id, env=env)
    lines = raw.strip().splitlines()
    return json.loads(lines[-1]) if lines and lines[-1].startswith("{") else {}


def seed_script(fix):
    """在容器内执行：导入夹具 → 真实激活发布。返回每步发布状态。"""
    return f'''
import json,sys
from app.store.mysql_client import mysql_conn,query
from app.service.wiki_activation import activate_now
from app.service.compiled_wiki import compile_book as _real_compile
fix={fix!r}
tmap={TYPE_MAP!r}
# 替身（明确标注）：隔离栈无外网模型，用一个确定性编译器生成主题页；
# 激活/发布/快照校验/撤回屏障仍走真实 wiki_activation + compiled_wiki.publish 事务。
async def _quote_compile(space,rows,directory):
    return dict(pages=[dict(title=r["topic"],aliases=[],
                            claims=[dict(text=r["content"],evidence_ids=[r["id"]])],links=[])
                       for r in rows],compile_cost=dict(model_calls=0,model_input_rows=0,cache_hits=0))
import app.service.compiled_wiki as _cw
_cw.compile_book=_quote_compile
with mysql_conn() as conn:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM knowledge_contents")
        cur.execute("DELETE FROM source_documents")
        cur.execute("DELETE FROM wiki_release_heads")
        cur.execute("DELETE FROM wiki_operations")
        cur.execute("DELETE FROM wiki_revoked_sources")
        cur.execute("DELETE FROM wiki_deleted_blocks")
        for s in fix["sources"]:
            cur.execute("INSERT INTO source_documents(source_id,name,source_type,generated_at,content) VALUES(%s,%s,%s,%s,%s)",
                        (s["source_id"],s["name"],tmap.get(s["source_type"],"project_plan"),s["generated_at"],s["content"]))
        for s in fix["sources"]:
            for sl in s["slices"]:
                cur.execute("INSERT INTO knowledge_contents(id,title,content,type,project_id,source_id,`start`,`end`,active) "
                            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (sl["id"],sl["title"],sl["content"],sl["type"],s["project_id"],
                             s["source_id"],sl["start"],sl["end"],0))  # 导入为候选，走真实激活
published=[]
for s in fix["sources"]:
    for sl in s["slices"]:
        if sl["active"]:
            try:
                r=activate_now(sl["id"],"owner",True,reason="HTTP双轮验收激活")
                published.append(dict(id=sl["id"],release=r.get("release_id")))
            except Exception as exc:
                published.append(dict(id=sl["id"],error=type(exc).__name__+":"+str(exc)[:120]))
print(json.dumps(dict(published=published),ensure_ascii=False))
'''


def run(out_path: Path) -> dict:
    token = secrets.token_urlsafe(32)
    passwd = secrets.token_hex(20)
    admin = secrets.token_hex(20)
    prefix = "kb-acc-" + secrets.token_hex(4)
    fix = json.loads(FIX.read_text(encoding="utf-8"))
    report = dict(stack=prefix, note="隔离栈真实双轮；候选取真实展示结果，不注入答案")

    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        (tmp / "tokens").write_text(json.dumps(
            {hashlib.sha256(token.encode()).hexdigest(): "u_jia"}), encoding="utf-8")
        override = tmp / "db.yml"
        override.write_text(
            "services:\n  harness:\n    volumes:\n"
            f"      - '{(ROOT / 'app').as_posix()}:/srv/wiki/app:ro'\n"
            f"      - '{(ROOT / 'knowledge').as_posix()}:/srv/wiki/knowledge:ro'\n"
            f"      - '{(ROOT / 'config').as_posix()}:/srv/wiki/config:ro'\n"
            "  evaldb:\n    image: mysql:8.0\n"
            '    command: ["--default-authentication-plugin=mysql_native_password"]\n'
            "    environment:\n      MYSQL_DATABASE: lab\n      MYSQL_USER: agent\n"
            "      MYSQL_PASSWORD: " + passwd + "\n      MYSQL_ROOT_PASSWORD: " + admin + "\n"
            "    networks: [sandbox]\n", encoding="utf-8")
        env_file = tmp / "empty"
        env_file.touch()
        env = dict(os.environ, MYSQL__DSN="mysql://agent:" + passwd + "@evaldb:3306/lab",
                   DEMO_DB="lab", LLM__API_KEY="", LLM__BASE_URL="", LLM__MODEL="",
                   RETRIEVAL__WIKI_ONLY="true",
                   AGENT_PRINCIPALS_FILE=str(tmp / "tokens"))
        cmd = _compose_cmd(prefix, override, env_file)
        try:
            _dc(cmd, "up", "--no-build", "-d", env=env)
            from app.config.provenance import fingerprint
            report["runtime_fingerprint"] = _dc(cmd, "exec", "-T", "harness", "python", "-c",
                "from app.config.provenance import fingerprint;print(fingerprint())", env=env)
            if report["runtime_fingerprint"] != fingerprint():
                raise RuntimeError("服务端与工作树运行指纹不同")
            for _ in range(90):
                try:
                    _dc(cmd, "exec", "-T", "evaldb", "sh", "-c",
                        'MYSQL_PWD="$MYSQL_PASSWORD" mysql -uagent lab -e "select 1"', env=env)
                    break
                except RuntimeError:
                    time.sleep(1)
            seed = ";\n".join(SCHEMA_SQL) + """;
INSERT INTO project_members(project_id,user_id,role,created_by) VALUES
('proj_jia','u_jia','owner','验收'),('proj_jia','owner','owner','验收'),
('proj_yi','u_yi','owner','验收'),('proj_yi','owner','owner','验收');
"""
            _dc(cmd, "exec", "-T", "evaldb", "sh", "-c",
                'MYSQL_PWD="$MYSQL_PASSWORD" mysql --default-character-set=utf8mb4 -uagent lab',
                data=seed, env=env)
            raw = _dc(cmd, "exec", "-T", "harness", "python", "-c",
                      seed_script(fix), env=env)
            report["seed"] = json.loads(raw.strip().splitlines()[-1])
            # 等就绪（发布文件落盘后 readyz 才过）；失败时抓容器日志便于诊断
            ready = {"status": "not_ready"}
            for _ in range(60):
                try:
                    ready, _ = _req(cmd, "/readyz", env=env)
                    if ready.get("status") == "ready":
                        break
                except Exception as exc:
                    ready = {"error": type(exc).__name__ + ":" + str(exc)[:120]}
                time.sleep(1)
            report["ready"] = ready
            if ready.get("status") != "ready":
                report["diagnostics"] = _dc(cmd, "ps", env=env)[-800:] + "\n" + \
                    _dc(cmd, "logs", "--tail=60", env=env)[-3000:]

            if ready.get("status") != "ready":
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                return report
            sess = "dual-" + secrets.token_hex(6)
            q1 = "甲项目8月29日的会议讲了什么？"
            first, tid1 = _req(cmd, "/api/chat", dict(space_id="space_jia", question=q1,
                                                     session_id=sess), token, env)
            tr1 = _trace(cmd, tid1, env)
            report["turn1"] = dict(question=q1, trace_id=tid1, reply=first.get("reply", ""),
                                   verdict=first.get("verdict", ""),
                                   clarification=first.get("clarify_reason", ""),
                                   tool_path=[s.get("name") for s in tr1.get("steps", [])])

            choices = first.get("clarification_choices") or []
            report["choices_returned"] = choices
            # 使用生产 API 公开的弹窗值，不从内部 trace 提取候选来替前端续办。
            q2 = choices[1]["value"] if len(choices) >= 2 else "第二个"
            second, tid2 = _req(cmd, "/api/chat", dict(space_id="space_jia", question=q2,
                                                      session_id=sess), token, env)
            tr2 = _trace(cmd, tid2, env)
            report["turn2"] = dict(question=q2, trace_id=tid2, reply=second.get("reply", ""),
                                   verdict=second.get("verdict", ""),
                                   evidence_ids=second.get("evidence_ids", []),
                                   tool_path=[s.get("name") for s in tr2.get("steps", [])])

            # 首轮必须从真实发布版本生成确认任务；不能伪造待办再单测提交接口。
            conflict_session = "conflict-" + secrets.token_hex(6)
            def conflict_turn(question):
                return _req(cmd, "/api/chat", dict(space_id="space_jia", question=question,
                            session_id=conflict_session), token, env)[0]
            diff = conflict_turn("甲项目当前押金是多少？")
            receipt = conflict_turn("请负责人确认")
            replay = conflict_turn("请负责人确认")
            report["conflict_confirmation"] = dict(first=diff, second=receipt, replay=replay)

            # 新会话直接"第二个"：不得继承刚才的候选
            fresh, tid3 = _req(cmd, "/api/chat", dict(space_id="space_jia", question="第二个",
                                                     session_id="fresh-" + secrets.token_hex(6)), token, env)
            report["fresh_second"] = dict(reply=fresh.get("reply", ""),
                                          evidence_ids=fresh.get("evidence_ids", []),
                                          trace_id=tid3)

            # 第一轮 trace 里 scope_options = 实际展示给用户的候选（按展示顺序）。
            report["candidates_shown"] = tr1.get("scope_options") or []
            report["selected_source"] = tr2.get("selected_source_id") or ""

            # 同一隔离栈跑 S-03 / B 歧义 / A 同源隔离；均为真实工具 + 真实发布态。
            probes = _dc(cmd, "exec", "-T", "harness", "python", "-c", '''
import json
from app.agent.harness.tools.identity import bind_identity
from app.agent.harness.tools.source import SourceLookupArgs,SourceReadArgs,source_lookup_handler,source_read_handler
def look(**kw):
    with bind_identity("u_jia","space_jia"):
        return source_lookup_handler(SourceLookupArgs(**kw))
def read(**kw):
    with bind_identity("u_jia","space_jia"):
        return source_read_handler(SourceReadArgs(**kw))
out={}
out["S03"]=look(doc_number="甲预决-0001",top_k=20)
out["S03_missing"]=look(doc_number="甲预决-9999",top_k=20)
out["B_top1"]=look(event_month_day="8月29日",top_k=1)
out["B_topic"]=look(event_month_day="8月29日",source_name="预算评审会",top_k=1)
out["A_read"]=read(source_id="SRC-JIA-M01",block_ids=["KB-JIA-001","KB-JIA-002"],page_size=5)
print(json.dumps(out,ensure_ascii=False,default=str))
''', env=env)
            p = json.loads(probes.strip().splitlines()[-1])
            report["probes"] = dict(
                s03_status=p["S03"]["status"], s03_source=[c["source_id"] for c in p["S03"]["candidates"]],
                s03_missing_status=p["S03_missing"]["status"],
                b_top1_status=p["B_top1"]["status"], b_top1_shown=len(p["B_top1"]["candidates"]),
                b_topic_status=p["B_topic"]["status"],
                a_read_ids=[x["block_id"] for x in p["A_read"]["passages"]],
                a_has_before_after=any("before" in x or "after" in x for x in p["A_read"]["passages"]),
            )

            # 撤回后再续办：新会话先问到候选，撤回 M02 后"第二个"必须重新核验。
            s4 = "revoked-" + secrets.token_hex(6)
            _req(cmd, "/api/chat", dict(space_id="space_jia", question="甲项目8月29日的会议讲了什么？",
                                        session_id=s4), token, env)
            _dc(cmd, "exec", "-T", "evaldb", "sh", "-c",
                'MYSQL_PWD="$MYSQL_PASSWORD" mysql -uagent lab -e '
                '"INSERT IGNORE INTO wiki_revoked_sources(space_id,source_id) VALUES '
                '(\'space_jia\',\'SRC-JIA-M02\')"', env=env)
            revoked_second, tid4 = _req(cmd, "/api/chat", dict(space_id="space_jia",
                question="第二个", session_id=s4), token, env)
            report["revoked_second"] = dict(reply=revoked_second.get("reply", ""),
                evidence_ids=revoked_second.get("evidence_ids", []), trace_id=tid4)
            report["candidate_source"] = "turn1.trace.scope_options（真实展示候选）"
        finally:
            stop = _dc(cmd, "down", "--volumes", env=env)
            report["teardown"] = "ok"

    checks = {
        "public_choices_match_trace": bool(report["candidates_shown"]) and
            [c.get("value") for c in choices] == report["candidates_shown"] and
            all(c.get("label") for c in choices),
        "conflict_explained": diff.get("verdict") == "conflict" and
            all(x in diff.get("reply", "") for x in ("10万元", "8万元")),
        "confirmation_received_once": bool(receipt.get("confirmation_id"))
            and receipt.get("verdict") == "submitted" and not replay.get("confirmation_id"),
        "ready": report.get("ready", {}).get("status") == "ready",
        "turn1_clarify": report.get("turn1", {}).get("verdict") == "awaiting_selection",
        "candidates_exact": set(report.get("candidates_shown") or []) == {"SRC-JIA-M01", "SRC-JIA-M02"},
        "turn2_second": ("3%" in report.get("turn2", {}).get("reply", "")
                         and "李四" in report.get("turn2", {}).get("reply", "")
                         and "KB-JIA-005" in report.get("turn2", {}).get("evidence_ids", [])
                         and report.get("selected_source") == "SRC-JIA-M02"),
        "no_cross_session_leak": not report.get("fresh_second", {}).get("evidence_ids"),
        "revoke_recheck": "KB-JIA-005" not in report.get("revoked_second", {}).get("evidence_ids", []),
        "s03_registry": report.get("probes", {}).get("s03_status") == "registry_no_topic"
                        and report.get("probes", {}).get("s03_source") == ["SRC-JIA-N01"],
        "s03_missing": report.get("probes", {}).get("s03_missing_status") == "doc_number_not_found",
        "b_top1_not_unique": report.get("probes", {}).get("b_top1_status") == "multiple"
                             and report.get("probes", {}).get("b_top1_shown") == 1,
        "b_topic_unique": report.get("probes", {}).get("b_topic_status") == "unique",
        "a_no_full_context": report.get("probes", {}).get("a_read_ids") == ["KB-JIA-001", "KB-JIA-002"]
                             and report.get("probes", {}).get("a_has_before_after") is False,
    }
    report["checks"] = checks
    report["passed"] = sum(checks.values())
    report["total"] = len(checks)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    r = run(Path(args.out))
    print(json.dumps({k: r.get(k) for k in ("ready", "turn1", "turn2", "fresh_second")},
                     ensure_ascii=False, indent=2))
    failed = [name for name, ok in r["checks"].items() if ok is not True]
    print(f"通过 {r['passed']}/{r['total']}，失败项：{failed}")
    raise SystemExit(1 if failed or not r["checks"] else 0)
