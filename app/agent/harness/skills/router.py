"""技能路由：把"会议/编号/比较"这类问题映射到已登记 skill 的执行方法。

定位（与 SKILL.md 说明包一致）：
- 这里只产出"方法 + 计划步骤"，不执行、不成文、不放行——执行权始终在主控。
- 复用现有工具注册表：source_lookup / source_read / wiki_search 都是只读能力，
  skill 不授予任何权限，权限由工具内部边界裁决。
- 默认回 fact_answer：没有专用方法时，主控走原有事实链，行为不变。

为什么单独一个文件：control.py 是治理骨架，不在这里堆业务分流；新增专用 skill
只需往 catalog 加目录 + 在本文件加一个方法函数，主控调用点保持一处。
"""
from __future__ import annotations

import re

# 来源追溯：会议/纪要/编号/记录内容/原文 等需要"定位来源→读切片"的问题
_SOURCE_HINT = re.compile(
    r"(会议|纪要|会庚|文号|编号|第\s*\d+\s*号|记录内容|原文|怎么写的|怎么说的|讲了什么|讨论了什么)"
)
# 比较：两方对照（含"分别"也走比较，因为要分别取两侧事实）
_COMPARE_HINT = re.compile(
    r"(哪个|谁|分别|对比|比较|versus|vs[．.])"
)
_COMPARE_TARGET = re.compile(r"(高|低|多|少|大|小|更|分别|对比|比较|和|与|、)")


# "谁负责/谁审批/谁批准"是疑问代词，不是两方比较
_NOT_COMPARE = re.compile(r"谁(?:负责|审批|批准|主管|牵头|签|是|来|能|可以)")


def _is_compare(q: str) -> bool:
    """比较 = 比较词 + 目标词同时出现；疑问代词句式不算比较。"""
    if _NOT_COMPARE.search(q):
        return False
    return bool(_COMPARE_HINT.search(q) and _COMPARE_TARGET.search(q))
# 会议日期（正文事件月日），用"月日"匹配，绝不读 generated_at
_EVENT_DAY = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
_DOC_NO = re.compile(r"([\u4e00-\u9fa5A-Za-z]+[-—]?\d{3,6})|第\s*(\d+)\s*号")
# 会议主题名：'预算评审会' / '返点规则讨论会' / '预算评审会议'。
# 只取带明确主题词的，排除'的会议/这次会议'这类泛称，避免误收同日所有来源。
_MEETING_TOPIC = re.compile(
    r"([\u4e00-\u9fa5]{2,10}?(?:评审会|讨论会|研讨会|评审会议|讨论会议|工作会议|会议纪要))"
)
_GENERIC_MEETING = ("的会议", "这次", "当天", "那个", "一场", "两场")

SKILL_SOURCE = "source_trace"
SKILL_COMPARE = "compare"
SKILL_FACT = "fact_answer"

# 长文/跨段指代：读到"负责该项"缺对象、或明确点名多页/长纪要时才启用 Reader。
# 普通短纪要一次读取可覆盖，不启动。
_READER_HINT = re.compile(r"(负责该(?:项|事项|议题)|该(?:项|事项)由|上述(?:议题|决定)由|补读第?[一二三四五六七八九十\d]+页)")
needs_reader = lambda question: bool(_READER_HINT.search(question or ""))


def detect_skill(question: str) -> str:
    """按执行方法选 skill：来源追溯 > 比较 > 默认事实。"""
    q = question.strip()
    if _SOURCE_HINT.search(q):
        return SKILL_SOURCE
    if _is_compare(q):
        return SKILL_COMPARE
    return SKILL_FACT


def event_day(question: str) -> str:
    """从问题里取事件月日（'8月29日'→'08-29'），取不到返回空。"""
    m = _EVENT_DAY.search(question)
    return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else ""


def doc_number(question: str) -> str:
    """从问题里取文号/编号（'甲预决-0001'/'第0001号'），取不到返回空。"""
    m = _DOC_NO.search(question)
    if not m:
        return ""
    return (m.group(1) or m.group(2) or "").strip()


def meeting_topic(question: str) -> str:
    """从问题里取会议主题名（'预算评审会'），取不到返回空。"""
    for m in _MEETING_TOPIC.finditer(question):
        name = m.group(1).lstrip("日月年号第")   # 剥掉"8月29日预算评审会"的日期残留
        if not any(g in name for g in _GENERIC_MEETING):
            # 去掉通用后缀，只留主题词，提高与来源标题的匹配率。
            return re.sub(r"(会议纪要|评审会议|讨论会议|工作会议)$", "", name)
    return ""


def source_plan(question: str, user_id: str, space_id: str) -> list[dict]:
    """来源追溯计划：先定位来源，再由主控按 status 决定是否读切片。"""
    steps = [{"tool": "source_lookup", "arguments": {
        "viewer_id": user_id, "space_id": space_id,
        "event_month_day": event_day(question),
        # 文号走正文定位（不靠来源标题），会议主题名匹配标题；两者不是问题主题。
        "doc_number": doc_number(question),
        "source_name": meeting_topic(question) if not doc_number(question) else "",
        "top_k": 20,
    }}]
    return steps


def compare_plan(question: str, asked_project: str, user_id: str,
                 as_of_date: str, *, space_ids: list[str] | None = None,
                 projects: list[str] | None = None,
                 known: list[tuple[str, str]] | None = None) -> list[dict]:
    """比较计划：只检索用户点名且已勾选的项目，各侧各取 top_k。

    整串检索 + 全局 top_k 会让高分侧把名额占满（甲 5/3/3 vs 乙 3），
    乙侧一条都进不了候选。分组后每侧独立取 top_k，两侧都进证据包。
    勾了甲乙丙却只问甲乙时，丙不得被检索来补缺侧；仅公共空间没有
    项目侧，不触发跨项目回退。
    """
    from app.agent.harness.skills import compare
    selected = [p for p in (projects or []) if p and p != 'general']
    if not selected:
        # 没有勾选任何项目空间：不跨项目回退。仅公共空间不能补比较的一侧。
        return []
    targets = compare.parse_targets(question, selected, known)
    # 只有高低排名才过滤掉无数值项；并列事实查询（分别/各是多少）的答案本身
    # 可能是文本枚举值（季结/月结、直营/代理），启用 require_value 会把它们清空。
    ranking = compare.is_ranking(question)
    steps = []
    for pid in targets:
        steps.append({"tool": "knowledge_search", "arguments": {
            "question": question, "user_id": user_id,
            "project": pid, "as_of_date": as_of_date,
            "cross_project": False,  # 锁定该项目；身份可读由 load_retrievable_items + 宿主复核保证
            "require_value": ranking,  # 排名才只召回含可比数值的条目；并列取数保留文本值
        }})
    return steps
