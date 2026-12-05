"""在用服务多轮问答验收：Q1（A+B）与 Q3（C）现场原话硬门槛。

与首轮脚本的区别：同一组共用 session，不同组用新 session；
每一轮都断言自然语言答复、实际目标与证据，任一业务断言失败即非零退出。
运行：
  .venv/Scripts/python.exe -B -m tests.accept_live_multiturn_qa \
      --out runs/live-multiturn-fixed.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

A_SPACES = ["space_jia", "space_yi"]
HEADERS = {"Content-Type": "application/json", "X-User-Id": "u_wang"}


def _post(url: str, question: str, session: str, spaces: list[str], timeout: int) -> dict:
    body = json.dumps(dict(question=question, space_id=spaces[0],
                           space_ids=spaces, session_id=session),
                      ensure_ascii=False).encode("utf8")
    req = Request(url, data=body, headers=HEADERS, method="POST")
    with urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


import re

# 乙侧预算金额单位；"项/人/编号"是被判失败的事项数量口径。
_AMOUNT_UNITS = ("万元", "元", "万", "亿")
_WRONG_METRIC = re.compile(r"(有\s*\d+\s*项|\d+\s*项(?:在执行|记录)?|由.{1,8}负责|编号为?\s*\S+)")


def _yi_budget_answer(third: dict) -> bool:
    """第三轮必须回答乙项目预算：金额+单位+乙侧证据，或明确缺乙预算。

    答事项数量/负责人/记录编号即判失败——即使项目锁定正确也不算通过。
    """
    reply = third.get("reply", "")
    ev = set(third.get("evidence_ids") or [])
    resolved = third.get("resolved_question") or ""
    # 指标必须留在还原问题里，否则检索必然跑偏。
    if "投放预算" not in resolved:
        return False
    # 答了事项数量/负责人/编号但不是在明确说"缺"：直接失败。
    if _WRONG_METRIC.search(reply) and not re.search(r"(没有|缺|未提供|无法).{0,12}(预算|金额)", reply):
        return False
    has_amount = bool(re.search(r"\d+(?:\.\d+)?\s*(" + "|".join(_AMOUNT_UNITS) + r")", reply))
    has_budget_word = "预算" in reply or "金额" in reply
    cites_jia = "V-37f0c97f" in ev or "甲项目当前投放预算为180万元" in reply
    if cites_jia:
        return False
    if has_amount:
        amounts = re.findall(r"\d+(?:\.\d+)?\s*(?:亿元|万元|元|万|亿)", reply)
        visible = set(re.findall(r"\[([^\]]+)\]", reply)) & ev
        supported = set()
        for item in third.get("evidence") or []:
            if (item.get("id") not in visible or item.get("project") != "proj_yi"
                    or item.get("status", "active") != "active" or not item.get("active", True)):
                continue
            for clause in re.split(r"[，,；;。\n]", item.get("content") or ""):
                match = re.search(r"投放预算\s*(?:为|是|：|:)??\s*(\d+(?:\.\d+)?\s*(?:亿元|万元|元|万|亿))", clause)
                if match:
                    supported.add(match[1].replace(" ", ""))
        return has_budget_word and all(a.replace(" ", "") in supported for a in amounts)
    # 没有依据时，必须明确说缺乙项目哪种预算，而不是泛泛澄清。
    return ("乙" in reply and "预算" in reply and
            bool(re.search(r"没有|缺少|缺乏|缺失|未提供|未检索到|无法确认", reply)))


def _check_q1(turns: list[dict]) -> dict:
    first, second, third = turns
    f1 = first.get("reply", "")
    f3 = third.get("reply", "")
    targets2 = set(second.get("compare_targets") or [])
    ev3 = third.get("evidence_ids") or []
    checks = {
        "首轮拒绝混比": "澄清" in f1 or "口径" in f1 or "无法" in f1,
        "次轮仍是甲乙比较": second.get("skill") == "compare" and targets2 == {"proj_jia", "proj_yi"},
        "次轮还原带已批口径": "已批" in (second.get("resolved_question") or ""),
        "次轮按已补口径推进": (second.get("reply", "").strip() != f1.strip()
                         and "请明确要比较的指标、口径与期间" not in second.get("reply", "")
                         and any(k in second.get("reply", "") for k in ("已批", "批复", "持平", "更高"))),
        "三轮不引用甲冒充乙": "V-37f0c97f" not in ev3 and "甲项目当前投放预算为180万元" not in f3,
        "三轮还原保留投放预算": "投放预算" in (third.get("resolved_question") or ""),
        "三轮答乙预算或明确缺依据": _yi_budget_answer(third),
    }
    return checks


def _check_q3(turns: list[dict]) -> dict:
    first, second = turns
    ev1 = first.get("evidence_ids") or []
    ev2 = second.get("evidence_ids") or []
    checks = {
        "首轮采用甲预算证据": "V-37f0c97f" in ev1,
        "次轮绑定上轮事实": "V-37f0c97f" in ev2,
        "同金额通用资料未顶替": "V-073a1b4b" not in ev2,
        "归属答复指向甲": "甲" in second.get("reply", ""),
    }
    return checks


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", default="http://127.0.0.1:8765/api/chat")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--timeout", type=int, default=90)
    args = p.parse_args()

    from uuid import uuid4
    q1_session = uuid4().hex
    q3_session = uuid4().hex
    q1_turns = [
        _post(args.url, "甲项目和乙项目谁的投放预算高？", q1_session, A_SPACES, args.timeout),
        _post(args.url, "按当前已批的投放预算比。", q1_session, A_SPACES, args.timeout),
        _post(args.url, "那乙项目当前有多少？", q1_session, A_SPACES, args.timeout),
    ]
    q3_turns = [
        _post(args.url, "甲项目的当前投放预算是多少？", q3_session, ["space_jia"], args.timeout),
        _post(args.url, "这笔钱是哪个项目的？", q3_session, ["space_jia"], args.timeout),
    ]
    q1_checks = _check_q1(q1_turns)
    q3_checks = _check_q3(q3_turns)
    passed = all(q1_checks.values()) and all(q3_checks.values())

    def brief(t):
        return dict(问题=t.get("raw_question") or t.get("question"),
                    还原=t.get("resolved_question"), 技能=t.get("skill"),
                    目标空间=t.get("plan_target_space_ids"),
                    证据=t.get("evidence_ids"), 答复=t.get("reply"),
                    裁决=t.get("publication_status"), 运行编号=t.get("run_id"))

    report = dict(入口=args.url, 身份="u_wang",
                  Q1=dict(会话=q1_session, 逐轮=[brief(t) for t in q1_turns], 检查=q1_checks),
                  Q3=dict(会话=q3_session, 逐轮=[brief(t) for t in q3_turns], 检查=q3_checks),
                  通过=passed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print("Q1", q1_checks)
    print("Q3", q3_checks)
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (HTTPError, OSError) as exc:
        print(f"在用服务不可用：{exc}", file=sys.stderr)
        sys.exit(2)
