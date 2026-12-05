"""长度约束的单一来源：文档原文可以很大，单条知识必须小。

- 来源文档存全量原文（MEDIUMTEXT，理论 16MB），只受 MAX_SOURCE_CHARS 限制；
- 知识条目是检索与引用的最小单元，正文硬上限 MAX_KNOWLEDGE_CHARS；
- 切块目标 CHUNK_TARGET_CHARS 只是建议粒度，真正的硬闸是 MAX_KNOWLEDGE_CHARS。

三者分开是为了：一份大文档可以切成很多条小知识，而不是让"文档能存多大"
和"一条知识能有多长"互相牵制。
"""

MAX_SOURCE_CHARS = 2_000_000   # 单次上传文档正文上限（约 6MB UTF-8，MEDIUMTEXT 16MB 内留余量）
MAX_KNOWLEDGE_CHARS = 2_000    # 单条知识正文硬上限（字符）
CHUNK_TARGET_CHARS = 600       # 文档类建议切块大小（字符）
