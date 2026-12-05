"""带原文区间的统一切分器：标题分层、对话结论及长文分块。

只负责生成候选片段，不写知识、不自动激活、不维护版本链。
上传服务负责原文与候选入库，负责人审核后才可检索。
"""

from __future__ import annotations

import re

from app.model.limits import MAX_SOURCE_CHARS, MAX_KNOWLEDGE_CHARS, CHUNK_TARGET_CHARS

# 来源类型 →（中文标签, ID 前缀字母）
SOURCE_TYPES: dict[str, tuple[str, str]] = {
    "product_doc": ("产品文档", "P"),
    "project_plan": ("项目方案", "J"),
    "meeting_note": ("会议记录", "M"),
    "group_chat": ("群聊记录", "C"),
    "case": ("历史案例", "H"),
    "chat_record": ("聊天记录", "Q"),   # 历史遗留，仅兼容旧数据，反馈不再使用
    "feedback": ("反馈", "F"),          # 反馈提交生成的候选知识来源
}

# 会议 / 群聊里判定"这是一条结论"的关键词
_CONCLUSION_HINTS = ("决定", "拍板", "确认", "结论", "定下来", "生效", "统一", "最终", "定为")

_MIN_LINE_LEN = 8  # 短于此的行不视为结论（"好的""收到"这类）

_CHUNK_MAX = CHUNK_TARGET_CHARS  # 文档类单条正文的建议长度；硬上限见 _KNOWLEDGE_MAX
_MAX_CONTENT = MAX_SOURCE_CHARS  # 来源文档正文硬上限（文档表可大）
_KNOWLEDGE_MAX = MAX_KNOWLEDGE_CHARS  # 单条知识正文硬上限（知识表要小）
_NO_CHUNK_LIMIT = ("meeting_note", "group_chat")  # 结论行提取分支不受 600 字建议限制（任务单任务一）


# --------------------------------------------------------- span 版切分（新链路）
# 每个片段携带原文起止位置：
# 恒有 chunk["text"] == content[chunk["start"]:chunk["end"]]，可从快照还原原文。


def _paragraph_spans(text: str) -> list[tuple[int, int]]:
    """非空段落的原文区间（左闭右开），按换行逐段扫描，保持原始顺序。"""
    spans: list[tuple[int, int]] = []
    pos = 0
    for raw in text.splitlines(keepends=True):
        start = pos
        pos += len(raw)
        line = raw.rstrip("\r\n")
        if line.strip():
            spans.append((start, start + len(line)))
    return spans


def _blank_line_spans(text: str) -> list[tuple[int, int]]:
    """二级边界：空行分隔的自然段（左闭右开）。

    一级是 Markdown 标题（_sections），二级是这里的空行段落，
    三级才是长度兜底。没有空行时返回整篇一段，退化为原行为。
    """
    spans: list[tuple[int, int]] = []
    pos = 0
    start = 0
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        if not line.strip():
            if pos > start:
                spans.append((start, pos))
            start = pos + len(raw)
        pos += len(raw)
    if pos > start:
        spans.append((start, pos))
    return spans or [(0, len(text))]


def _split_long_spans(text: str) -> list[dict]:
    """三级降级装箱：空行段边界 → 单行边界 → 长度硬切。

    块 text 恒为原文的连续切片，绝不改写内容。
    """
    spans: list[tuple[int, int]] = []
    for bs, be in _blank_line_spans(text):
        block = text[bs:be]
        # 段内先按非空行聚合；空行段之间绝不合并（这是二级边界的意义）
        buf: tuple[int, int] | None = None
        for s, e in _paragraph_spans(block):
            s, e = bs + s, bs + e
            if e - s > _CHUNK_MAX:  # 单行超长：三级硬切
                if buf is not None:
                    spans.append(buf)
                    buf = None
                k = s
                while e - k > _CHUNK_MAX:
                    spans.append((k, k + _CHUNK_MAX))
                    k += _CHUNK_MAX
                if e - k > 0:
                    buf = (k, e)
            elif buf is None:
                buf = (s, e)
            elif e - buf[0] > _CHUNK_MAX:
                spans.append(buf)
                buf = (s, e)
            else:
                buf = (buf[0], e)
        if buf is not None:
            spans.append(buf)
    return [{"text": text[s:e], "start": s, "end": e} for s, e in spans]


def _conclusion_line_spans(text: str) -> list[dict]:
    """会议/群聊的结论行 span 版：长度 ≥ 8 且含结论关键词的整行。"""
    hits: list[dict] = []
    pos = 0
    for raw in text.splitlines(keepends=True):
        start = pos
        pos += len(raw)
        line = raw.rstrip("\r\n")
        stripped = line.strip()
        if (
            len(stripped) >= _MIN_LINE_LEN
            and any(h in stripped for h in _CONCLUSION_HINTS)
        ):
            hits.append({"text": text[start : start + len(line)], "start": start, "end": start + len(line)})
    return hits


def split_to_chunks(source_type: str, content: str) -> list[dict]:
    """新上传链路的切分入口：返回带原文位置的片段列表。

    与字符串版的差别（任务单任务一的决定）：
    - 每个片段携带 start/end，可从快照还原原文，相邻片段是同一材料的不同片段；
    - 会议/群聊零命中时不整篇硬塞一条，而是回退到普通分块——原文全量保留，
      但这些块只是候选（候选资格由 review_status 管，关键词不批准任何东西）；
    - '尚未确认'这类行会因含'确认'被挑出——这是预期行为，拦截靠确认环节。
    """
    if not content.strip():
        return []
    # 借鉴 MarkdownHeaderTextSplitter：把标题路径随正文传递，而不伪造原文偏移。
    out = []
    for lo, hi, path in _sections(content):
        block = content[lo:hi]
        if path and hi < len(content) and len(block.strip().splitlines()) == 1:
            # 单独的上层标题是路径，不应成为可发布的“结论”。
            continue
        parts = _conversation_spans(block) if source_type in _NO_CHUNK_LIMIT else []
        for chunk in parts or _split_long_spans(block):
            out.append(dict(chunk, start=lo+chunk["start"], end=lo+chunk["end"],
                            section_path=path))
    return _enforce_knowledge_limit(out)


def _enforce_knowledge_limit(chunks: list[dict]) -> list[dict]:
    """单条知识硬闸：任何分支的块超长都再切成连续切片，不改写原文。

    文档类建议切 600 字，但对话行的"提议-决定-限定"合并可能更长；
    这里在出口统一兜底，保证 knowledge_contents.content 恒 ≤ _KNOWLEDGE_MAX。
    切片后 text 仍等于 content[start:end]，溯源不变量不变。
    """
    out: list[dict] = []
    for chunk in chunks:
        text = chunk["text"]
        if len(text) <= _KNOWLEDGE_MAX:
            out.append(chunk)
            continue
        base = chunk["start"]
        for i in range(0, len(text), _KNOWLEDGE_MAX):
            piece = text[i:i + _KNOWLEDGE_MAX]
            out.append(dict(chunk, text=piece, start=base + i,
                            end=base + i + len(piece)))
    return out


def _sections(content):
    """按嵌套标题分节；围栏内的示例标题不参与分类。"""
    start = pos = 0
    stack = []
    fence = ""
    for line in content.splitlines(keepends=True):
        stripped = line.strip()
        mark = re.match(r"^(`{3,}|~{3,})", stripped)
        heading = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$", line)
        if fence:
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = ""
        elif mark:
            fence = mark[1]
        elif heading:
            if pos > start:
                yield start, pos, [s for _, s in stack]
            level = len(heading[1])
            stack = [(n,s) for n,s in stack if n < level]
            stack.append((level, re.sub(r"\s+#+$", "", heading[2]).strip()))
            start = pos
        pos += len(line)
    if pos > start:
        yield start, pos, [s for _, s in stack]


def candidate_kind(default, path):
    """只采用明确栏目名，不把来源类型、正文关键词或模型猜测当作分类。"""
    if default != "uncategorized":
        return default
    kinds = {"规则制度":"rule", "操作说明":"operation", "项目进展":"progress",
             "历史经验":"lesson", "经验教训":"lesson", "操作步骤":"operation"}
    return next((kinds[s] for s in reversed(path) if s in kinds), default)


def _conversation_spans(text: str) -> list[dict]:
    """纯文本没有线程编号：仅合并相邻的提议/问题、决定和明确限定，不跨空行。"""
    anchors = {r["start"] for r in _conclusion_line_spans(text)}
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1]+len(line))
    ranges = []
    for i, raw in enumerate(lines):
        # 例如“负责人：同意。”不足八字，但属于对上一行的有效回复。
        prev = lines[i-1].strip() if i else ""
        proposal = bool(prev and ("建议" in prev or prev.endswith(("？","?"))))
        reply = bool(re.search(r"(?:^|[：:])\s*(?:同意|可以先试|批准|不同意)", raw))
        if offsets[i] not in anchors and not (proposal and reply):
            continue
        lo = i-1 if proposal and offsets[i-1] not in anchors else i
        hi = i+1
        while hi < len(lines) and re.match(r"\s*(?:补充[：:]|仅限|例外[：:]|适用范围[：:]|生效时间[：:])", lines[hi]):
            hi += 1
        if ranges and lo < ranges[-1][1]:
            ranges[-1] = (ranges[-1][0], max(hi, ranges[-1][1]))
        else:
            ranges.append((lo, hi))
    chunks = []
    for lo, hi in ranges:
        start = offsets[lo]
        end = offsets[hi]-len(lines[hi-1])+len(lines[hi-1].rstrip("\r\n"))
        chunks.append({"start":start, "end":end, "text":text[start:end]})
    return chunks


