"""规模测试造数：400 篇带可检索事实的文档 + 配套知识条目（甲/乙/丙/通用各 100 篇）。

用法：
    python -m scripts.seed_documents --dry-run     # 只看样本与统计，不写库
    python -m scripts.seed_documents               # 实际写入
    python -m scripts.seed_documents --rollback    # 按 seed1000- 前缀删除

数据全部带 seed1000- 前缀，与原有 8 条物理隔离；写入失败整批回滚。
切分复用 split_to_chunks，保证 text == content[start:end] 与 2000 字硬闸。
"""
from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from uuid import uuid4

from app.model.limits import MAX_KNOWLEDGE_CHARS
from app.service.ingest_service import split_to_chunks, candidate_kind
from app.store.mysql_client import mysql_conn, query

PREFIX = "seed1000-"
SEED = 20261130
TOTAL = 400

# 四个维度：甲 / 乙 / 丙 三个真实项目 + 一个团队通用空间。
# 用户校正：早前把"丙项目"错造进 general，现还原为独立 proj_bing，general 仅作通用知识。
PROJECTS = ["proj_jia", "proj_yi", "proj_bing", "general"]
PROJECT_WEIGHTS = [1, 1, 1, 1]  # 四类各 100 篇

# 来源配比（用户确认，按 4/3 等比放大到 400）：会议 132 / 群聊 132 / 方案 56 / 案例 40 / 产品 40
SOURCE_QUOTA = {
    "meeting_note": 132,
    "group_chat": 132,
    "project_plan": 56,
    "case": 40,
    "product_doc": 40,
}
# 各来源内部长度分层（长 / 中 / 短），合计等于配额
# 方案 A：长文本仅保留每类 2 篇作切分压力样本，中文本压缩，其余转短
LENGTH_MIX = {
    "meeting_note": {"long": 2, "mid": 8, "short": 122},
    "group_chat": {"long": 2, "mid": 8, "short": 122},
    "project_plan": {"long": 2, "mid": 8, "short": 46},
    "case": {"long": 0, "mid": 4, "short": 36},
    "product_doc": {"long": 2, "mid": 8, "short": 30},
}
LENGTH_RANGES = {"long": (4000, 8000), "mid": (500, 1500), "short": (60, 300)}

FACT_LABELS = {
    "meeting_note": "会议决议", "group_chat": "预算决议", "project_plan": "项目方案",
    "case": "历史案例", "product_doc": "功能说明",
}
KNOWLEDGE_TYPES = {
    "meeting_note": "progress", "group_chat": "rule", "project_plan": "operation",
    "case": "lesson", "product_doc": "rule",
}
NAMES = ["张三", "李四", "王五", "赵六", "钱七", "孙八", "周九", "吴十"]
PLACES = ["A 会议室", "B 会议室", "线上会议室", "三楼洽谈室"]
SECTIONS = ["预算管理", "会议安排", "责任人", "结算周期", "执行反馈", "风险提示"]
FILLER_EXTRA = [
    "补充条款：本条记录需经项目负责人复核后归档。",
    "执行说明：相关数值以正式批复文件为准，讨论过程不作为最终依据。",
    "范围限定：仅适用于本条记录所述场景，不自动延伸到其他项目。",
]


def build_plan(rng: random.Random) -> list[dict]:
    """按来源×长度×项目生成确定性清单；激活做分层配额。"""
    slots = []
    for source, quota in SOURCE_QUOTA.items():
        mix = LENGTH_MIX[source]
        assert sum(mix.values()) == quota, (source, mix, quota)
        for band, n in mix.items():
            for _ in range(n):
                slots.append({"source_type": source, "band": band})

    # 项目分配：甲乙丙通用四类均分 100 篇，随机打乱后按序绑定
    projects = []
    for p, w in zip(PROJECTS, PROJECT_WEIGHTS):
        projects.extend([p] * (len(slots) // len(PROJECTS)))
    while len(projects) < len(slots):
        projects.append(PROJECTS[len(projects) % len(PROJECTS)])
    rng.shuffle(projects)
    for slot, project in zip(slots, projects):
        slot["project_id"] = project

    # 案例/产品文档每项目各 10 篇：强制重分配这两类的项目归属
    for source in ("case", "product_doc"):
        idx = [i for i, s in enumerate(slots) if s["source_type"] == source]
        for j, i in enumerate(idx):
            slots[i]["project_id"] = PROJECTS[(j // 10) % len(PROJECTS)]
    rng.shuffle(slots)

    # 激活分层：每项目 × 每来源至少 5 篇，再随机补足到约 20%
    active_flags: dict[int, bool] = {}
    groups = defaultdict(list)
    for i, s in enumerate(slots):
        groups[(s["project_id"], s["source_type"])].append(i)
    for ids in groups.values():
        for i in ids[:5]:
            active_flags[i] = True
    remaining = [i for i in range(len(slots)) if i not in active_flags]
    target = int(len(slots) * 0.20)
    for i in rng.sample(remaining, max(0, target - len(active_flags))):
        active_flags[i] = True

    for i, s in enumerate(slots):
        s["active"] = i in active_flags
        s["seq"] = i
    return slots


def fact_sentence(source: str, project_label: str, rng: random.Random, sid: str) -> str:
    name = rng.choice(NAMES)
    amount = rng.choice([180, 200, 220, 240, 260, 280, 300])
    date = f"2025-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
    if source == "meeting_note":
        return f"会议确认：{project_label}投放预算为 {amount} 万元，负责人{name}，记录编号 {sid}。"
    if source == "group_chat":
        return f"提议把{project_label}预算调整至 {amount} 万元。\n决定：同意，由{name}执行，记录编号 {sid}。"
    if source == "project_plan":
        return f"{project_label}方案预算 {amount} 万元，{date} 启动，负责人{name}，记录编号 {sid}。"
    if source == "case":
        return f"上次{project_label}因排期冲突导致延期，教训是提前确认资源，记录编号 {sid}。"
    return f"产品模块支持{project_label}预算查询与结算跟踪，由{name}维护，记录编号 {sid}。"


def fill_to(target: int, seed_text: str, rng: random.Random) -> str:
    """用可复现的补充句把正文拉到目标长度，不引入空行边界。"""
    out = seed_text
    while len(out) < target:
        out += "\n" + rng.choice(FILLER_EXTRA)
    return out


def make_content(slot: dict, project_label: str, sid: str, rng: random.Random) -> str:
    source, band = slot["source_type"], slot["band"]
    lo, hi = LENGTH_RANGES[band]
    target = rng.randint(lo, hi)
    if source in ("group_chat", "meeting_note"):
        # 这两类走 _conversation_spans：每个含结论关键词的行会被单独提取成块。
        # 用真实对话轮次拉长，每轮 3 行（提议/决定/限定），避免填充句被误当结论行。
        turns = max(1, min(30, target // 110))
        lines = []
        for j in range(turns):
            amount = rng.choice([180, 200, 220, 240, 260, 280, 300])
            name = rng.choice(NAMES)
            month = rng.randint(1, 12)
            if source == "group_chat":
                lines.append(f"提议：把{project_label}预算调整至 {amount} 万元，编号 {sid}-{j}。")
                lines.append(f"决定：同意，由{name}执行，编号 {sid}-{j}。")
                lines.append(f"限定：需在 2025 年 {month} 月完成复核，编号 {sid}-{j}。")
            else:
                lines.append(f"会议讨论：{project_label}第 {j+1} 项议题涉及预算 {amount} 万元，编号 {sid}-{j}。")
                lines.append(f"会议决定：由{name}负责该项，编号 {sid}-{j}。")
                lines.append(f"会议限定：2025 年 {month} 月前完成，编号 {sid}-{j}。")
        return "\n".join(lines)

    paras = {"short": 1, "mid": 3, "long": 9}[band]
    per = max(80, target // paras)
    parts = []
    for j in range(paras):
        section = FACT_LABELS[source] if paras == 1 else f"{SECTIONS[(j + len(source)) % len(SECTIONS)]}{j + 1}"
        body = fill_to(per, fact_sentence(source, project_label, rng, sid), rng)
        parts.append(f"# {section}\n{body}")
    return "\n\n".join(parts)


def generated_time(source: str, rng: random.Random) -> datetime:
    if source == "case":
        base, span = datetime(2023, 1, 1), 500   # 历史案例偏旧：2023—2024 上半年
    elif source == "project_plan":
        base, span = datetime(2025, 1, 1), 300   # 项目方案偏新：2025 年
    else:
        base, span = datetime(2024, 1, 1), 700
    return base + timedelta(days=rng.randint(0, span))


def build_all() -> tuple[list[dict], list[dict]]:
    rng = random.Random(SEED)
    slots = build_plan(rng)
    docs, questions = [], []
    for s in slots:
        i = s["seq"]
        source, project = s["source_type"], s["project_id"]
        project_label = {"proj_jia": "甲项目", "proj_yi": "乙项目", "proj_bing": "丙项目", "general": "通用"}[project]
        sid = f"{PREFIX}{i:04d}"
        content = make_content(s, project_label, sid, rng)
        title = f"{project_label}{FACT_LABELS[source]}第{i + 1:04d}号"
        chunks = split_to_chunks(source, content)
        docs.append(dict(
            source_id=sid, name=f"{title}.md", generated_at=generated_time(source, rng),
            source_type=source, content=content, project_id=project, title=title,
            knowledge_type=KNOWLEDGE_TYPES[source], active=s["active"], chunks=chunks,
            band=s["band"],
        ))
        if len(questions) < 50 and s["active"]:
            questions.append(dict(
                question=f"{project_label}{FACT_LABELS[source]}第{i + 1:04d}号的记录内容是什么？",
                asked_project=project, expected_source=sid, expected_kind=KNOWLEDGE_TYPES[source],
            ))
    return docs, questions


def preflight() -> None:
    n = query("SELECT COUNT(*) n FROM source_documents WHERE source_id LIKE %s", (PREFIX + "%",))[0]["n"]
    if n:
        raise SystemExit(f"已存在 {n} 条 {PREFIX} 数据，请先执行 --rollback")


def write(docs: list[dict]) -> dict:
    src_rows, kn_rows = [], []
    for d in docs:
        src_rows.append((d["source_id"], d["name"], d["generated_at"], d["source_type"], d["content"]))
        for c in d["chunks"]:
            kind = candidate_kind(d["knowledge_type"], c.get("section_path", []))
            kn_rows.append((
                "V-" + uuid4().hex[:8], d["title"], c["text"], kind,
                d["project_id"], d["source_id"], c["start"], c["end"],
                json.dumps(c.get("section_path", []), ensure_ascii=False),
                int(d["active"]),
            ))
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO source_documents(source_id,name,generated_at,source_type,content) "
                "VALUES(%s,%s,%s,%s,%s)", src_rows)
            cur.executemany(
                "INSERT INTO knowledge_contents"
                "(id,title,content,type,project_id,source_id,`start`,`end`,section_path,active) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", kn_rows)
    return dict(documents=len(src_rows), knowledge=len(kn_rows),
                active_knowledge=sum(r[-1] for r in kn_rows))


def rollback() -> dict:
    with mysql_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM knowledge_contents WHERE source_id LIKE %s", (PREFIX + "%",))
            kn = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM source_documents WHERE source_id LIKE %s", (PREFIX + "%",))
            src = cur.fetchone()[0]
            cur.execute("DELETE FROM knowledge_contents WHERE source_id LIKE %s", (PREFIX + "%",))
            cur.execute("DELETE FROM source_documents WHERE source_id LIKE %s", (PREFIX + "%",))
    return dict(knowledge_deleted=kn, documents_deleted=src)


def main() -> None:
    p = argparse.ArgumentParser(description="灌入规模测试数据")
    p.add_argument("--dry-run", action="store_true", help="只生成样本与统计，不写库")
    p.add_argument("--rollback", action="store_true", help="按前缀删除已灌数据")
    a = p.parse_args()

    if a.rollback:
        print("回滚:", rollback())
        return

    docs, questions = build_all()
    chunks = [c for d in docs for c in d["chunks"]]
    lengths = [len(d["content"]) for d in docs]
    print(f"文档 {len(docs)} 篇 / 知识 {len(chunks)} 条 / 激活文档 {sum(d['active'] for d in docs)} 篇")
    print("source_type:", dict(Counter(d["source_type"] for d in docs)))
    print("project:", dict(Counter(d["project_id"] for d in docs)))
    print("长度分层:", dict(Counter(d["band"] for d in docs)))
    print("时间口径: case 2023-2024上半年 / project_plan 2025 / 其余随机")
    print(f"正文长度 min/avg/max: {min(lengths)}/{sum(lengths) // len(lengths)}/{max(lengths)}")
    print("超长块:", sum(1 for c in chunks if len(c["text"]) > MAX_KNOWLEDGE_CHARS), "条")
    for d in docs[:3]:
        c = d["chunks"][0]
        print("  样本:", d["source_id"], d["title"], "字数", len(d["content"]),
              "块数", len(d["chunks"]), "|", repr(c["text"])[:70])
    if a.dry_run:
        print(f"dry-run 完成，未写库；将生成 {len(questions)} 个标准问句")
        return

    preflight()
    print("写入完成:", write(docs))
    with open("runs/seed1000-questions.json", "w", encoding="utf-8") as f:
        json.dump(questions, f, ensure_ascii=False, indent=2)
    print("问句集: runs/seed1000-questions.json")


if __name__ == "__main__":
    main()
