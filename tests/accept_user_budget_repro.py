"""甲乙预算手测反例；仅用于存在当前/方案冲突的演示快照，不是通用预算金标。"""
import argparse
import json
import re
import sys
from pathlib import Path
from uuid import uuid4
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", action="store_true", help="走工作树的开发 HTTP 应用，不代替在用服务")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    case = dict(question="甲项目和乙项目谁的投放预算高？", space_id="space_jia",
                space_ids=["space_jia", "space_yi"], session_id=uuid4().hex)
    headers = {"Content-Type": "application/json", "X-User-Id": "u_wang"}
    if args.worktree:
        from fastapi.testclient import TestClient
        from app.controller.server import app
        with TestClient(app) as client:
            response = client.post("/api/chat", json=case, headers=headers)
            response.raise_for_status()
            data = response.json()
    else:
        request = Request("http://127.0.0.1:8765/api/chat", data=json.dumps(case).encode(), headers=headers)
        with urlopen(request, timeout=60) as response:
            data = json.load(response)
    reply = data.get("reply") or ""
    checks = dict(目标项目准确=set(data.get("compare_targets") or []) == {"proj_jia", "proj_yi"},
                  待对齐而不放行=(data.get("publication_status") or {}).get("route") == "clarify",
                  明示缺少口径=any(s in reply for s in ("口径","多值","多个","方案","期间")),
                  未断言排名=not re.search(r"[<>＞＜]|[甲乙]项目(?:的投放预算)?(?:更高|最高)", reply))
    report = dict(入口="工作树应用" if args.worktree else "本机8765", 身份="u_wang", 请求=case,
                  回答=reply, 裁决=data.get("publication_status"), 证据=data.get("evidence_ids"),
                  轨迹=data.get("trace_path"), 检查=checks, 通过=all(checks.values()))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(checks)
    return 0 if report["通过"] else 1


if __name__ == "__main__":
    sys.exit(main())
