"""冻结切分样例校验：tests/split_cases.json 的断言逐条对照实现。

运行：python tests/test_split_cases.py
任何一条不过即说明切分实现偏离了冻结规范——先修代码，不许改样例。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.service.ingest_service import _MAX_CONTENT, _KNOWLEDGE_MAX, split_to_chunks
from app.model.limits import MAX_SOURCE_CHARS, MAX_KNOWLEDGE_CHARS

ROOT = Path(__file__).resolve().parent.parent


def build_content(spec: dict) -> str:
    kind = spec["kind"]
    if kind == "repeat":
        return spec["char"] * spec["count"]
    if kind == "literal":
        return spec["value"]
    if kind == "paragraphs":
        parts = []
        for p in spec["paragraphs"]:
            parts.append(p["prefix"] + p["body_repeat"] * p["body_times"])
        return spec["join"].join(parts)
    raise ValueError(f"未知 content_spec: {kind}")


def check(sample: dict, failures: list[str]) -> None:
    sid = sample["id"]
    content = build_content(sample["content_spec"])
    a = sample["assert"]
    chunks = split_to_chunks(sample["source_type"], content)

    def fail(msg: str) -> None:
        failures.append(f"[{sid}] {msg}")

    # 通用不变量：text === content[start:end]，左闭右开
    for i, c in enumerate(chunks):
        if content[c["start"] : c["end"]] != c["text"]:
            fail(f"chunk{i} text 与原文区间不一致")

    if "chunk_count" in a and len(chunks) != a["chunk_count"]:
        fail(f"块数 {len(chunks)} != 期望 {a['chunk_count']}")

    if "chunk_lengths_exact" in a:
        got = [len(c["text"]) for c in chunks]
        if got != a["chunk_lengths_exact"]:
            fail(f"块长 {got} != 期望 {a['chunk_lengths_exact']}")

    if "all_within_600" in a and any(len(c["text"]) > 600 for c in chunks):
        fail("存在超过 600 字的块")

    if "candidate_count" in a and len(chunks) != a["candidate_count"]:
        fail(f"候选数 {len(chunks)} != 期望 {a['candidate_count']}")

    if "candidate_texts_exact" in a:
        got = [c["text"] for c in chunks]
        if got != a["candidate_texts_exact"]:
            fail(f"候选行不符: {got}")

    if "restores_original" in a:
        # S-01：拼接（忽略切分点丢弃的边界换行）必须还原原文
        merged = "".join(c["text"] for c in chunks).replace("\n", "")
        if merged != content.replace("\n", ""):
            fail("拼接后无法还原原文")

    if "hit_count_zero" in a:
        # 零命中回退：块覆盖了全部段落，即原文无内容丢失
        covered = sum(e - s for c in chunks for s in [c["start"]] for e in [c["end"]])
        para_total = sum(e - s for s, e in _para_spans(content))
        if covered != para_total:
            fail(f"回退分块覆盖 {covered} != 段落总量 {para_total}")

    print(f"[{sid}] {'PASS' if not any(f.startswith(f'[{sid}]') for f in failures) else 'FAIL'}"
          f"  块数={len(chunks)} 块长={[len(c['text']) for c in chunks]}")


def _para_spans(text: str):
    from app.service.ingest_service import _paragraph_spans
    return _paragraph_spans(text)


def main() -> None:
    spec = json.loads((ROOT / "tests" / "split_cases.json").read_text(encoding="utf-8"))
    failures: list[str] = []
    for sample in spec["samples"]:
        check(sample, failures)

    # 全局规则：文档上限与单条上限分离
    if _MAX_CONTENT != MAX_SOURCE_CHARS or _MAX_CONTENT != 2_000_000:
        failures.append("[GLOBAL] 文档正文上限应为 2000000")
    if _KNOWLEDGE_MAX != MAX_KNOWLEDGE_CHARS or _KNOWLEDGE_MAX != 2_000:
        failures.append("[GLOBAL] 单条知识上限应为 2000")

    # 超长块必须在出口被硬切，且仍满足 text == content[start:end]
    long_text = "甲" * 5_000
    long_chunks = split_to_chunks("product_doc", long_text)
    if any(len(c["text"]) > _KNOWLEDGE_MAX for c in long_chunks):
        failures.append("[GLOBAL] 存在超过 2000 字的知识块")
    if any(long_text[c["start"]:c["end"]] != c["text"] for c in long_chunks):
        failures.append("[GLOBAL] 长块硬切后原文不变量被破坏")

    print()
    if failures:
        print("== 失败明细 ==")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print("全部冻结样例校验通过。")


if __name__ == "__main__":
    main()
