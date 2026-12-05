"""同份会议材料两种问法；作为配对诊断，不计作两个独立长文任务。"""
from copy import deepcopy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.eval_evidence_completion_abc import ROOT, _load_tasks, _run_one
from app.config.provenance import fingerprint


def main():
    precise = next(t for t in _load_tasks() if t["id"] == "LF-01")
    overview = deepcopy(precise)
    overview.update(id="LF-01-summary", question="甲项目8月29日的会议具体讲了什么？",
                    required_points=["设备排期", "分两批验收", "陈安"])
    fp = fingerprint()
    rows = [_run_one(t, "C", n, model="real", first_pages=1, version=fp)
            for n in range(3) for t in (precise, overview)]
    passed = all(r["coverage"] == 1 and r["citation_support"] == 1
                 and "KB-LF1-002" in r["reply"] and "999万元" not in r["reply"]
                 and r["trace_summary"]["usage_covered"] == 1 for r in rows)
    path = ROOT / "runs/meeting-scope-v2-paired.json"
    path.write_text(json.dumps(dict(通过=passed,运行指纹=fp,评分版本="meeting-scope-v2",
        综述问题=overview["question"],综述必答点=overview["required_points"],运行=rows),
        ensure_ascii=False, indent=2), encoding="utf8")
    print("配对通过" if passed else "配对未通过")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
