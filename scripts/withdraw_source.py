"""本地负责人撤回入口；不删除审计原文。"""
import argparse
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.service.source_lifecycle import withdraw_source

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="由空间负责人撤回来源全部修订")
    for key in ("operator_id", "space_id", "source_type", "source_id"):
        parser.add_argument("--" + key.replace("_", "-"), required=True)
    print(withdraw_source(**vars(parser.parse_args())))
