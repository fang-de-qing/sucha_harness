"""离线自测：不花 token，验证过滤机制与节点逻辑。

跑法：python -m pytest -q（若没装 pytest，直接 python tests/test_pipeline.py）
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent.workflow.pipeline import ask
from app.capability.knowledge_store import get_store
from app.capability.retriever import hard_filter, keyword_search
from app.config.settings import settings


def test_knowledge_shape():
    items = get_store().load()
    assert len(items) >= 8
    required = {"id", "project", "scope", "topic", "version", "effective_date", "status", "supersedes", "source", "content"}
    assert all(required <= set(i) for i in items)


def test_hard_filter_drops_deprecated_and_wrong_project():
    items = get_store().load()
    kept, trace = hard_filter(items, "项目A")
    kept_ids = {i["id"] for i in kept}
    assert "KB-A-001" not in kept_ids          # 旧版本被剔
    assert "KB-B-001" not in kept_ids          # 别项目被剔
    assert "KB-A-004" not in kept_ids          # 待确认被剔
    assert "KB-G-001" in kept_ids              # 通用知识保留
    assert any(t["reason"] == "deprecated" for t in trace)
    assert any(t["reason"] == "wrong_project" for t in trace)


def test_keyword_search_prefers_exact_topic():
    items, _ = hard_filter(get_store().load(), "项目A")
    hits = keyword_search(items, "项目A 投放预算", top_k=3)
    assert hits and hits[0]["item"]["id"] == "KB-A-002"


def test_clarify_on_unknown_project():
    result = asyncio.run(ask("项目C的投放预算是多少？"))
    assert "需要澄清" in result["reply"]
    assert result["evidence_ids"] == []


def test_old_version_never_leaks():
    result = asyncio.run(ask("项目A的投放预算之前说100万，现在到底是多少？"))
    assert "KB-A-001" not in result["evidence_ids"]
    assert "180万元" in result["reply"]
    assert any(t["reason"] == "deprecated" for t in result["filtered_out"])


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} passed")
