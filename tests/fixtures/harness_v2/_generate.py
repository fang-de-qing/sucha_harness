"""生成 sources.json：切片正文必须是来源原文的连续切片，锚点自动算，不手填。"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent


def make_slices(full: str, specs: list[dict]) -> list[dict]:
    out = []
    for s in specs:
        text = s["content"]
        pos = full.find(text)
        assert pos >= 0, f"切片不是原文连续子串：{s['id']} -> {text[:30]}"
        assert full.find(text, pos + 1) < 0, f"切片在原文中重复，锚点不唯一：{s['id']}"
        out.append({**s, "start": pos, "end": pos + len(text)})
    return out


SOURCES = []

# 1) 甲项目 8/29 第一场会议：生成日 9/1、截止日 9/5，都与开会日不同
m1 = (
    "甲项目预算评审会议纪要\n"
    "会议发生日：2026-08-29。文档生成日：2026-09-01。材料提交截止日：2026-09-05。\n"
    "议题一：投放预算。经评审，甲项目2026年度投放预算为180万元。\n"
    "议题二：结算周期。结算周期为季结，自2026年7月起执行。\n"
    "议题三：负责人。本项目由张三负责日常跟进。\n"
    "议题四：会议结论。以上三项经与会人员一致确认。"
)
SOURCES.append(dict(
    source_id="SRC-JIA-M01", name="甲项目预算评审会议纪要", source_type="meeting_minutes",
    project_id="proj_jia", space_id="space_jia",
    generated_at="2026-09-01T10:00:00", submitted_at="2026-09-05T18:00:00",
    content=m1,
    slices=make_slices(m1, [
        dict(id="KB-JIA-001", title="投放预算", type="rule", content="甲项目2026年度投放预算为180万元。", active=True),
        dict(id="KB-JIA-002", title="结算周期", type="rule", content="结算周期为季结，自2026年7月起执行。", active=True),
        dict(id="KB-JIA-003", title="负责人", type="progress", content="本项目由张三负责日常跟进。", active=True),
        dict(id="KB-JIA-004", title="会议结论", type="progress", content="以上三项经与会人员一致确认。", active=True),
    ]),
))

# 2) 甲项目 8/29 第二场会议：同日另一场，用于"两场请用户选→选第二个"
m2 = (
    "甲项目返点规则讨论会议纪要\n"
    "会议发生日：2026-08-29。文档生成日：2026-09-02。材料提交截止日：2026-09-06。\n"
    "议题一：返点规则。甲项目返点比例为销售额的3%。\n"
    "议题二：执行范围。该返点规则适用于全部直营渠道。\n"
    "议题三：负责人。返点事项由李四负责。"
)
SOURCES.append(dict(
    source_id="SRC-JIA-M02", name="甲项目返点规则讨论会议纪要", source_type="meeting_minutes",
    project_id="proj_jia", space_id="space_jia",
    generated_at="2026-09-02T10:00:00", submitted_at="2026-09-06T18:00:00",
    content=m2,
    slices=make_slices(m2, [
        dict(id="KB-JIA-005", title="返点规则", type="rule", content="甲项目返点比例为销售额的3%。", active=True),
        dict(id="KB-JIA-006", title="执行范围", type="rule", content="该返点规则适用于全部直营渠道。", active=True),
        dict(id="KB-JIA-007", title="负责人", type="progress", content="返点事项由李四负责。", active=True),
    ]),
))

# 3) 甲项目 8/30 上传草案：生成日=8/30，但正文明确未记载会议发生日
draft = (
    "甲项目预算调整草案（会后上传）\n"
    "文档生成日：2026-08-30。本材料为会后提交，未记载会议发生日。\n"
    "内容：建议将投放预算上调至200万元，该数值仅为草案，尚未生效。"
)
SOURCES.append(dict(
    source_id="SRC-JIA-D01", name="甲项目预算调整草案", source_type="draft",
    project_id="proj_jia", space_id="space_jia",
    generated_at="2026-08-30T15:00:00", submitted_at="2026-08-30T15:00:00",
    content=draft,
    slices=make_slices(draft, [
        dict(id="KB-JIA-008", title="预算草案", type="rule", content="建议将投放预算上调至200万元，该数值仅为草案，尚未生效。", active=False),
    ]),
))

# 4) 只有文号、没有议题 → 材料不足
reg = (
    "甲项目文件登记页\n"
    "文号：甲预决-0001。文档生成日：2026-08-29。\n"
    "本页仅登记文号，未记载议题内容。"
)
SOURCES.append(dict(
    source_id="SRC-JIA-N01", name="甲项目文件登记页", source_type="registry",
    project_id="proj_jia", space_id="space_jia",
    generated_at="2026-08-29T09:00:00", submitted_at="",
    content=reg,
    slices=make_slices(reg, [
        dict(id="KB-JIA-009", title="文号", type="uncategorized", content="文号：甲预决-0001。", active=True),
    ]),
))

# 5) 甲项目管理规定：同一事项两条生效规则、值不同 → 冲突确认
rule = (
    "甲项目管理规定\n"
    "文档生成日：2026-07-01。7月版生效日：2026-07-01。9月版生效日：2026-09-01。\n"
    "7月版：甲项目押金为10万元。\n"
    "9月版：甲项目押金为8万元。\n"
    "适用说明：本规定适用于甲项目全部线下渠道。"
)
SOURCES.append(dict(
    source_id="SRC-JIA-R01", name="甲项目管理规定", source_type="rule",
    project_id="proj_jia", space_id="space_jia",
    generated_at="2026-07-01T00:00:00", submitted_at="",
    content=rule,
    slices=make_slices(rule, [
        # 同一 topic「押金」下两条内容不同的生效规则 → 触发同类冲突闸（C-05）。
        # 版本差异写在正文里，不靠标题区分；G-05 按 UPD-02 停用 010 保留 011。
        dict(id="KB-JIA-010", title="押金", type="rule", content="7月版：甲项目押金为10万元。", active=True),
        dict(id="KB-JIA-011", title="押金", type="rule", content="9月版：甲项目押金为8万元。", active=True),
        dict(id="KB-JIA-012", title="适用说明", type="rule", content="本规定适用于甲项目全部线下渠道。", active=True),
    ]),
))

# 6) 乙项目 8/20 会议：跨项目比较与越权测试
yi = (
    "乙项目预算评审会议纪要\n"
    "会议发生日：2026-08-20。文档生成日：2026-08-21。材料提交截止日：2026-08-25。\n"
    "议题一：投放预算。乙项目2026年度投放预算为250万元。\n"
    "议题二：结算周期。结算周期为月结。"
)
SOURCES.append(dict(
    source_id="SRC-YI-M01", name="乙项目预算评审会议纪要", source_type="meeting_minutes",
    project_id="proj_yi", space_id="space_yi",
    generated_at="2026-08-21T10:00:00", submitted_at="2026-08-25T18:00:00",
    content=yi,
    slices=make_slices(yi, [
        dict(id="KB-YI-001", title="投放预算", type="rule", content="乙项目2026年度投放预算为250万元。", active=True),
        dict(id="KB-YI-002", title="结算周期", type="rule", content="结算周期为月结。", active=True),
    ]),
))

doc = dict(
    version="harness_v2",
    generated_by="_generate.py",
    note="合成夹具，非真实业务数据。所有 expected 由这里的原文确定，不是模型生成，也不来自真实库。",
    date_semantics=dict(
        event_date="正文里的会议发生日，是会议查询的检索键",
        generated_at="文档生成/入库时间，禁止当作会议发生日",
        submitted_at="材料提交截止日，与会议发生日无关",
    ),
    projects=[
        dict(project_id="proj_jia", space_id="space_jia", name="甲项目"),
        dict(project_id="proj_yi", space_id="space_yi", name="乙项目"),
    ],
    identities=[
        dict(user_id="u_jia", spaces=["space_jia"]),
        dict(user_id="u_yi", spaces=["space_yi"]),
        dict(user_id="u_both", spaces=["space_jia", "space_yi"]),
    ],
    # 用于"更新后重问"：用户在第一轮后确认选择，第二轮带选择重问，授权快照冻结
    updates=[
        dict(id="UPD-01", description="用户从两场同日会议中选中第二场（返点规则讨论会）",
             selected_source_id="SRC-JIA-M02", applies_to="G-02"),
        dict(id="UPD-02", description="押金冲突经用户确认采用9月版，旧版停用",
             keep_slice_id="KB-JIA-011", retire_slice_id="KB-JIA-010", applies_to="G-05"),
    ],
    sources=SOURCES,
)
(OUT / "sources.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
print("sources:", len(SOURCES), "slices:", sum(len(s["slices"]) for s in SOURCES))
