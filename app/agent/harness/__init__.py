"""治理主链的手写控制流（harness 构型）。

对外入口：control.ask（键与 pipeline.ask 一致，chat/评测无感切换）。
构件：tools/（注册表 + 只读知识工具）、planner（计划三道关）、
state（TypedDict 增量键）、control（triage→plan→execute→verify→answer 主环）。
"""
