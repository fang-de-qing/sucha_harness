"""工具包出口：一张显式注册清单。

import 顺序不该决定「有哪些工具」——这里一眼看清治理主链挂了哪几个能力。
新增工具：在 knowledge.py 里写声明，然后加进下面的 register(...)。
"""

from app.agent.harness.tools import knowledge, source
from app.agent.harness.tools.registry import get, invoke, names, register, specs, unregister

register(
    knowledge.knowledge_search,
    knowledge.project_list,
    knowledge.wiki_read,
    knowledge.wiki_search,
    knowledge.source_impact,
    source.source_lookup,
    source.source_read,
)
