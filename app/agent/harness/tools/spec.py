"""工具的声明：一个工具 = 一段元数据 + 一个函数。

与 my-harness 同款纪律：参数用 pydantic 模型而不是 docstring——
同一份 schema 有两个消费者：执行器拿它校验，planner 拿它生成/核对计划。
写成注释只有人看得懂；写成模型则两边读的是同一个定义。

与 my-harness 的差异：byte-challenge 没有预算（budget）配置段，
默认超时用本模块常量，工具可单独覆盖。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel

DEFAULT_TOOL_TIMEOUT_SECONDS = 30.0

# 入参是「已经校验过的参数模型实例」，出参任意（执行器会做 JSON 安全化）。
Handler = Callable[[Any], Any]


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的全部静态信息。冻结，因为它描述的不是状态，是身份。"""

    name: str
    description: str
    args: type[BaseModel]
    handler: Handler
    capability: str = "generic"          # 能力类型：planner 按能力选工具，不认具体名字
    read_only: bool = True                 # False = 有副作用；治理主链只挂只读工具
    timeout_seconds: float | None = None   # None = DEFAULT_TOOL_TIMEOUT_SECONDS
    retryable: bool = True

    def schema(self) -> dict[str, Any]:
        """给调试接口 / 给 planner 看的形状。不含 handler，函数不能序列化。"""
        return {
            "name": self.name,
            "capability": self.capability,
            "description": self.description,
            "parameters": self.args.model_json_schema(),
            "read_only": self.read_only,
            "timeout_seconds": self.timeout_seconds,
        }


def tool(
    *,
    name: str,
    description: str,
    args: type[BaseModel],
    capability: str = "generic",
    read_only: bool = True,
    timeout_seconds: float | None = None,
    retryable: bool = True,
):
    """装饰器只负责「组装声明」，不负责注册。

    注册放在 tools/__init__.py 的一张显式清单里——import 顺序不该决定
    「有哪些工具」。这一点与 my-harness 相同。
    """

    def wrap(handler: Handler) -> ToolSpec:
        return ToolSpec(
            name=name,
            description=description,
            args=args,
            handler=handler,
            capability=capability,
            read_only=read_only,
            timeout_seconds=timeout_seconds,
            retryable=retryable,
        )

    return wrap
