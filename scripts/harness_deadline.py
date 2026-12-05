"""给当前迭代计算五分钟断点；不杀进程、不自行修改 Codex 目标状态。"""
import argparse
import json
from datetime import datetime,timedelta,timezone
from pathlib import Path
from uuid import uuid4

WORK_MINUTES=5
RESUME_HOURS=4
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["start","check","finish"])
    p.add_argument("--state",type=Path,default=Path("runs/harness-deadline.json"))
    args=p.parse_args()
    now=datetime.now(timezone.utc)
    if args.action=="start":
        data=dict(开始=now.isoformat(),截至=(now+timedelta(minutes=WORK_MINUTES)).isoformat(),状态="进行中")
    else:
        data=json.loads(args.state.read_text(encoding="utf8"))
        if args.action=="finish":
            data.update(状态="已完成",完成=now.isoformat())
        elif data["状态"]=="进行中" and now>=datetime.fromisoformat(data["截至"]):
            data.update(状态="应暂停",建议续跑=(now+timedelta(hours=RESUME_HOURS)).isoformat())
    args.state.parent.mkdir(parents=True,exist_ok=True)
    tmp=args.state.with_name(uuid4().hex+".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
    tmp.replace(args.state)
    print(json.dumps(data,ensure_ascii=False))
