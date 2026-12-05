"""技能目录：发现 skills/*/SKILL.md，先给摘要，选中后才读正文。

纪律（与 Yuxi / deepagents 一致）：
- 读 SKILL.md 只是取"方法说明"，不注册工具、不放大权限——权限在工具层。
- 摘要（name + description）常驻，正文按需读，已读的可复用。
- 重复 name 直接报错；基础技能缺失时拒绝列出，避免静默降级到空技能集。
"""

from __future__ import annotations

import re
from hashlib import sha256
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent
BASE_SKILL = "fact_answer"          # 基础技能：缺它就不启用新版技能目录
ENABLED = ("fact_answer", "source_trace", "compare", "clarify_confirm")

_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


class SkillCatalogError(RuntimeError):
    pass


@dataclass(frozen=True)
class SkillSummary:
    name: str
    description: str
    path: str                        # 相对 skills/ 的路径，供按需读取


def _parse(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8-sig")
    m = _FRONTMATTER.match(text)
    if not m:
        raise SkillCatalogError(f"{path.name} 缺少 YAML frontmatter")
    fields: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip().strip('"\'')
    name, desc = fields.get("name", ""), fields.get("description", "")
    if not name or not desc:
        raise SkillCatalogError(f"{path.name} 的 name/description 不完整")
    return name, desc


@lru_cache(maxsize=1)
def summaries() -> tuple[SkillSummary, ...]:
    """列出启用技能的摘要。重复标识报错，基础技能缺失拒绝启用。"""
    found: dict[str, SkillSummary] = {}
    for skill_id in ENABLED:
        path = SKILL_ROOT / skill_id / "SKILL.md"
        if not path.is_file():
            if skill_id == BASE_SKILL:
                raise SkillCatalogError(f"基础技能缺失：{path}")
            continue
        name, desc = _parse(path)
        if name in found:
            raise SkillCatalogError(f"重复技能标识：{name}")
        if name != skill_id:
            raise SkillCatalogError(f"技能名称与登记目录不符：{skill_id} → {name}")
        found[name] = SkillSummary(
            name=name, description=desc,
            path=f"{skill_id}/SKILL.md",
        )
    return tuple(found.values())


def load_body(name: str) -> str:
    """按需读全文。只认摘要里登记过的技能，不接受任意路径。"""
    for s in summaries():
        if s.name == name:
            return (SKILL_ROOT / s.path).read_text(encoding="utf-8-sig")
    raise SkillCatalogError(f"未登记的技能：{name}")


def resolve(skill_id: str) -> SkillSummary | None:
    """把已校验的 skill_id 映射成摘要；未知返回 None（调用方回基础技能）。"""
    for s in summaries():
        if s.name == skill_id or s.path.startswith(skill_id + "/"):
            return s
    return None


def skill_version(skill_id: str) -> str:
    """实际加载的 SKILL.md 指纹，供 trace 绑定技能版本；缺失返回空串。"""
    s = resolve(skill_id)
    if s is None:
        return ""
    return sha256((SKILL_ROOT / s.path).read_bytes()).hexdigest()[:12]
