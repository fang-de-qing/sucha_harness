"""写入暂停断点；暂停与单次唤醒由当前线程的目标和调度接口执行。"""
import json
from datetime import datetime,timedelta,timezone
from pathlib import Path

if __name__=='__main__':
    now=datetime.now(timezone(timedelta(hours=8)))
    checkpoint=dict(暂停时间=now.isoformat(),续跑时间=(now+timedelta(hours=4)).isoformat(),
                    目标='量化问答 Agent 相对通用模型的表现，落实评测、追踪、部署、安全四要素',
                    下一步='沿用已完成的四轮 release-pair 答卷，生成最终计分卡，复核逐案例质量，运行发布门禁，补齐部署手册与评测报告。')
    out=Path(__file__).resolve().parents[1]/'runs'/'harness-resume-checkpoint.json'
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(checkpoint,ensure_ascii=False,indent=2),encoding='utf8')
    print(checkpoint['续跑时间'])

