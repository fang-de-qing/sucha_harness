"""CLI 入口：自检 / 单问 / 全量评测。

    python -m app.main --self-test
    python -m app.main --ask "项目A当前投放预算是多少？"
    python -m app.main --evaluate --label harness-v1
    python -m app.main --evaluate --label baseline --no-filter

--no-filter 用于跑基线对照（关掉硬过滤），对比时注意 label 要区分开。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging

from app.agent.workflow.pipeline import ask
from app.config.settings import backend_label
from app.service.eval_service import evaluate
from app.store.runlog import append_run, save_report

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


async def self_test() -> int:
    from app.capability.knowledge_store import get_store
    from app.service.eval_service import load_cases

    items = get_store().load()
    cases = load_cases()
    print(f"[self-test] 知识条目 {len(items)} 条，测试题 {len(cases)} 题，后端 {backend_label()}")
    ids = {i["id"] for i in items}
    broken = [c["id"] for c in cases if not set(c["evidence_ids"]) <= ids]
    print(f"[self-test] 证据 ID 引用异常：{broken or '无'}")
    return 0 if not broken and items and cases else 1


async def main() -> None:
    parser = argparse.ArgumentParser(description="团队知识问答 Agent Harness")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--ask", metavar="QUESTION")
    parser.add_argument("--user", default="", help="可信身份 user_id；带它走 MySQL 读取链路")
    parser.add_argument("--space", default="", help="业务问答查询空间，例如 space_jia")
    parser.add_argument("--as-of", dest="as_of", default="", help="业务日期 YYYY-MM-DD；默认今天")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--label", default="harness-v1")
    parser.add_argument("--no-filter", action="store_true", help="基线对照：关闭硬过滤")
    args = parser.parse_args()

    if args.self_test:
        raise SystemExit(await self_test())

    if args.ask:
        if args.user:
            if not args.space:
                parser.error("带身份的业务问答必须指定 --space")
            from app.agent.harness.control import ask as business_ask
            result = await business_ask(args.ask, user_id=args.user, space_id=args.space, as_of_date=args.as_of)
        else:
            result = await ask(args.ask, as_of_date=args.as_of)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        append_run({"mode": "ask", **result})
        return

    if args.evaluate:
        if args.no_filter:
            from app.config.settings import settings

            object.__setattr__(settings.retrieval, "hard_filter", False)
        report = await evaluate(args.label)
        print(json.dumps(report.summary(), ensure_ascii=False, indent=2))
        print(f"报告已保存：{save_report(report)}")
        return

    parser.print_help()


if __name__ == "__main__":
    asyncio.run(main())
