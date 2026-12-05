"""运行配置：模型、关键词检索、路径及 MySQL；敏感信息只从环境读取。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent.parent


def _load_dotenv() -> None:
    """极简 .env 加载：只补 key=value，已有环境变量优先。

    不引入 python-dotenv，避免额外的配置加载依赖。
    .env 已加入 .gitignore，key 不会进版本库。
    """
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()


@dataclass(frozen=True)
class LLMConfig:
    """模型网关。没配 key 时整条链路走规则降级，不阻塞评测。"""

    api_key: str = field(default_factory=lambda: os.getenv("LLM__API_KEY", ""))
    base_url: str = field(default_factory=lambda: os.getenv("LLM__BASE_URL", ""))
    model: str = field(default_factory=lambda: os.getenv("LLM__MODEL", ""))
    trust_env: bool = field(default_factory=lambda: os.getenv("LLM__TRUST_ENV", "false").lower() == "true")
    temperature: float = field(default_factory=lambda: float(os.getenv("LLM__TEMPERATURE", "0.1")))
    timeout_seconds: float = field(default_factory=lambda: float(os.getenv("LLM__TIMEOUT", "20")))

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)


@dataclass(frozen=True)
class RetrievalConfig:
    """检索参数。硬过滤是必做，top_k 只控制过滤后候选数。"""

    backend: str = "keyword"  # 正文补查固定使用关键词，无外部索引
    top_k: int = field(default_factory=lambda: int(os.getenv("RETRIEVAL__TOP_K", "3")))
    # 硬过滤开关：默认开。关掉它是为了基线对照（裸关键词检索），不是日常使用。
    hard_filter: bool = field(default_factory=lambda: os.getenv("RETRIEVAL__HARD_FILTER", "true").lower() == "true")


@dataclass(frozen=True)
class PathConfig:
    """数据落盘位置，都相对项目根，避免换机器就找不到。"""

    knowledge_file: Path = field(default_factory=lambda: ROOT / "knowledge" / "examples.json")
    cases_file: Path = field(default_factory=lambda: ROOT / "tests" / "cases.json")
    runs_dir: Path = field(default_factory=lambda: ROOT / "runs")


@dataclass(frozen=True)
class MysqlConfig:
    """本地 MySQL（任务单任务二）。DSN 只从 .env 读，密码不进脚本/日志。

    连不上不算启动失败——上层据此判断是否启用 MySQL 写入源，
    未启用时沿用 JSON 固定样例路径，降级可见。
    """

    dsn: str = field(default_factory=lambda: os.getenv("MYSQL__DSN", ""))
    demo_db: str = field(default_factory=lambda: os.getenv("DEMO_DB", "team_knowledge_demo"))
    snapshot_dir: Path = field(default_factory=lambda: ROOT / os.getenv("SNAPSHOT_DIR", "data/snapshots"))

    @property
    def configured(self) -> bool:
        return bool(self.dsn)




@dataclass(frozen=True)
class Settings:
    llm: LLMConfig = field(default_factory=LLMConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    paths: PathConfig = field(default_factory=PathConfig)
    mysql: MysqlConfig = field(default_factory=MysqlConfig)


settings = Settings()


def backend_label() -> str:
    """当前作答后端，写进每条运行结果。降级可见是硬规矩。"""
    return f"llm:{settings.llm.model}" if settings.llm.configured else "rule"
