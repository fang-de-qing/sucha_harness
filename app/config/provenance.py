"""发布指纹：把"实际会被加载的资产"纳入摘要，而不是只 hash Python 文件。

历史上这里只覆盖 app/**/*.py，导致改了 SKILL.md 或治理策略后镜像指纹不变，
签收时无法证明同版本。现在按组显式列出参与运行的资产；.env / 凭据 /
私有答卷一律不进指纹，环境只记录非敏感的开关与模型标识。
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[2]   # app/config/provenance.py → 项目根

# 分组是签收口径：任一组变化都必须重新签收，不能只看总体 hash。
# 镜像里实际存在、因此可在容器内现场重算的资产。其余（测试/脚本/Dockerfile）
# 只能由宿主机签收，不能要求容器证明。
RUNTIME_GROUPS = (
    "application_py", "skill_markdown", "worker_markdown",
    "governance", "config_json",
)

GROUPS = {
    "application_py": ("app", "*.py"),
    "skill_markdown": ("app/agent/harness/skills", "*.md"),
    "worker_markdown": ("app/agent/harness/workers", "*.md"),
    "governance": ("knowledge/governance", "*.md"),
    "config_json": ("config", "*.json"),
    "harness_fixtures": ("tests/fixtures/harness_v2", "*.json"),
    "harness_scorer": ("tests", "eval_harness_v2.py"),
    "reader_test": ("tests", "test_harness_reader.py"),
    "trace_audit": ("tests", "trace_audit.py"),
    "reader_ablation": ("tests", "eval_reader_ablation.py"),
    "paired_driver": ("tests", "eval_paired_agent_model.py"),
    "release_ops": ("tests", "accept_release_ops.py"),
    "longform_fixtures": ("tests/fixtures/harness_longform", "*.json"),
    "release_script": ("scripts", "release_freeze.py"),
    "deploy": ("deploy", "compose.yml"),
    "deploy_lock": ("deploy", "requirements-linux.lock"),
    "image_recipe": (".", "Dockerfile"),
    "docker_ignore": (".", ".dockerignore"),
}

# 只记录名称和值类型，绝不把 .env 的值写进指纹/清单。
_SWITCH_ENV = (
    "RETRIEVAL__WIKI_ONLY", "RETRIEVAL__HARD_FILTER", "RETRIEVAL__TOP_K",
    "LLM__TRUST_ENV", "LLM__TEMPERATURE", "LLM__TIMEOUT",
)


def _digest_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _collect(groups=None) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for group, spec in GROUPS.items():
        if groups is not None and group not in groups:
            continue
        base, pattern = spec
        root = ROOT / base
        paths = ([root / pattern] if root.is_file() else
                 sorted(root.rglob(pattern)) if root.is_dir() else [])
        out[group] = {
            p.relative_to(ROOT).as_posix(): _digest_file(p)
            for p in paths if p.is_file()
        }
    return out


def _digest(groups) -> str:
    h = sha256()
    for group, files in sorted(_collect(groups).items()):
        h.update(group.encode() + b"\0")
        for name, digest in sorted(files.items()):
            h.update(name.encode() + b"\0" + digest.encode() + b"\0")
    return h.hexdigest()


def fingerprint() -> str:
    """运行时指纹：只包含镜像里真实存在、容器可现场重算的资产。"""
    return _digest(RUNTIME_GROUPS)


def release_fingerprint() -> str:
    """签收指纹：额外覆盖夹具、评分器、驱动与镜像配方（仅宿主机可算）。"""
    return _digest(None)


def environment_fingerprint() -> dict:
    """非敏感运行开关与模型标识；缺失用量不猜。"""
    from app.config.settings import settings
    return {
        "switches": {k: os.getenv(k, "") for k in _SWITCH_ENV},
        "model": {
            "configured": settings.llm.configured,
            "id": settings.llm.model,
            "base_url": settings.llm.base_url,
            "sampling": {"temperature": settings.llm.temperature,
                         "timeout_seconds": settings.llm.timeout_seconds},
        },
        "retrieval": {"backend": "keyword", "top_k": settings.retrieval.top_k,
                      "hard_filter": settings.retrieval.hard_filter},
    }


def release_manifest() -> dict:
    """可写进 manifest.json 的分组摘要；不含任何凭据或答卷正文。"""
    groups = _collect()
    return {
        "fingerprint": fingerprint(),          # 容器可比对的运行时指纹
        "release_fingerprint": release_fingerprint(),
        "container_verifiable_groups": list(RUNTIME_GROUPS),
        "groups": groups,
        "environment": environment_fingerprint(),
    }
