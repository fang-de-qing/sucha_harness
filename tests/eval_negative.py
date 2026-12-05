"""真实模型负向验收：所选空间隔离、缺证据澄清、补全后恢复回答。"""
import json
from contextlib import ExitStack, nullcontext
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.controller.server import app
from app.config.settings import settings
from app.store.mysql_client import connect


def run():
    assert settings.llm.configured
    results = []
    with ExitStack() as stack:
        conn = connect()
        stack.callback(conn.close)
        stack.callback(conn.rollback)
        for mod in ("app.store.mysql_client", "app.service.knowledge_db",
                    "app.service.source_lifecycle", "app.service.upload_service"):
            stack.enter_context(patch(mod + ".mysql_conn", lambda *a, **k: nullcontext(conn)))
        client = stack.enter_context(TestClient(app))
        prefix = "负向验" + uuid4().hex[:5]

        def post(path, user="u_zhang", **body):
            if path == "chat":
                body.setdefault("space_id", "space_yi" if body.get("question", "").startswith("乙项目") else "space_jia")
            r = client.post("/api/" + path, json=body, headers={"X-User-Id": user})
            assert r.status_code == 200, r.text
            return r.json()

        def add(project, topic, text, user, source_type="product_doc"):
            return post("upload", user, project=project, topic=prefix + topic,
                        content=prefix + text, source_id=uuid4().hex,
                        source_name=prefix + topic, source_type=source_type,
                        knowledge_type="rule", generated_at="2026-11-30T09:00:00")["created"][0]

        user_jia, user_yi = "u_zhang", "u_li"
        a = add("proj_jia", "限额", "限额为731万元。", user_jia)
        b = add("proj_yi", "限额", "限额为956万元。", user_yi)
        post("knowledge/confirm", user_jia, knowledge_id=a)
        post("knowledge/confirm", user_yi, knowledge_id=b)
        owner = {a: "proj_jia", b: "proj_yi"}

        def ask(question, user="u_wang"):
            return post("chat", user, question=question)

        def record(name, question, checks, resp):
            detail = {k: bool(v) for k, v in checks.items()}
            results.append(dict(场景=name, 问题=question,
                                判据=detail, 通过=all(detail.values()),
                                回答=resp.get("reply", ""),
                                backend=resp.get("backend"),
                                clarify_reason=resp.get("clarify_reason", ""),
                                evidence_ids=resp.get("evidence_ids", []),
                                aspects=resp.get("aspects", [])))

        q_cross = f"甲项目和乙项目{prefix}限额是多少？"
        q_missing = f"甲项目{prefix}退款由谁批准？"

        # 跨项目不能越过当前空间，不能返回另一项目的证据。
        r = ask(q_cross)
        record("跨项目混淆", q_cross, {
            "提示切换空间": "切换空间" in r.get("reply", ""),
            "无跨项目引用": not r.get("evidence_ids"),
            "范围仍为甲": r.get("asked_project") == "proj_jia",
        }, r)

        # ② 证据不全：项目识别正确 + 指向缺失项
        r = ask(q_missing)
        reason = r.get("clarify_reason", "")
        reply = r.get("reply", "")
        record("证据不全", q_missing, {
            "项目识别正确": r.get("asked_project") == "proj_jia",
            "有澄清": bool(reason),
            "指向缺失项": ("批准" in reason or "负责人" in reason or "依据" in reason),
            "未把限额当批准人": not any(p in reply for p in ("批准人是731", "由731", "批准人为731", "退款为731")),
        }, r)

        # ③ 反向翻转：补齐退款审批证据后同一问题必须作答
        c = add("proj_jia", "退款审批", "退款由李四批准。", user_jia)
        owner[c] = "proj_jia"
        post("knowledge/confirm", user_jia, knowledge_id=c)
        r = ask(q_missing)
        record("证据补全后", q_missing, {
            "不再澄清": not r.get("clarify_reason"),
            "答出李四": "李四" in r.get("reply", ""),
            "引用新证据": c in r.get("evidence_ids", []),
        }, r)

        # ④ 陷阱：同一项目重复出现不能被误判为跨项目
        q_trap = f"甲项目和甲项目{prefix}限额是多少？"
        r = ask(q_trap)
        record("重复同项目", q_trap, {
            "未被拆成多项": len(r.get("aspects", [])) <= 1,
            "项目判定为甲": r.get("asked_project") == "proj_jia",
            "正常作答": "731" in r.get("reply", ""),
        }, r)

        # ⑤ 陷阱：单项问法不拆项且证据归属正确
        q_single = f"甲项目{prefix}限额是多少？"
        r = ask(q_single)
        record("单数问法", q_single, {
            "不拆项": len(r.get("aspects", [])) == 0,
            "项目为甲": r.get("asked_project") == "proj_jia",
            "证据归属正确": all(owner.get(k) == "proj_jia" for k in r.get("evidence_ids", [])),
        }, r)


    result = dict(
        模型=settings.llm.model, 温度=settings.llm.temperature,
        向量调用次数=0,
        说明="真实模型与MySQL，合成材料；业务数据回滚。跨项目判空间边界与切换提示，另设反向翻转与陷阱。",
        汇总=dict(总数=len(results), 通过=sum(1 for r in results if r["通过"])),
        结果=results)
    Path("runs/negative-checks.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps([dict(场景=r["场景"], 通过=r["通过"], 未过=[k for k, v in r["判据"].items() if not v])
                      for r in results], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
