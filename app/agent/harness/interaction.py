"""统一续办交互协议（执行文档 G3 / 第四节）。

四个 Skill 的澄清/确认都汇入同一种 interaction：
  {id, kind, prompt, choices:[{id,label}], allow_text, expires_at}
- 选项从授权检索结果或可选口径生成，不从回复正文反解析；
- 提交用 resume={interaction_id, choice_id} 或同会话自由文本，回到同一原任务；
- 关闭弹窗与取消待办是两种动作；过期/撤回的选择一律不消费。
旧前端继续支持文本与 clarification_choices，本模块是增量协议，不破坏旧契约。
"""
from __future__ import annotations

import time
from hashlib import sha256


def build(kind: str, prompt: str, choices, run_id: str,
          ttl_seconds: int = 300) -> dict:
    """构造一个交互对象；id 由输入确定（幂等），expires_at 为绝对时间戳。"""
    norm = [{"id": str(cid), "label": str(label)} for cid, label in (choices or [])]
    seed = f"{run_id}|{kind}|{prompt}|" + "|".join(c["id"] for c in norm)
    return {
        "id": sha256(seed.encode()).hexdigest()[:16],
        "kind": kind,
        "prompt": prompt,
        "choices": norm,
        "allow_text": True,
        "expires_at": time.time() + ttl_seconds,
    }


def is_expired(interaction: dict | None) -> bool:
    if not interaction:
        return True
    try:
        return float(interaction.get("expires_at", 0)) <= time.time()
    except (TypeError, ValueError):
        return True


def valid_choice(interaction: dict | None, choice_id: str) -> bool:
    """选择必须在有效期内且在候选列表里；过期交互不接受任何选择。"""
    if is_expired(interaction) or not choice_id:
        return False
    return any(c.get("id") == choice_id for c in (interaction or {}).get("choices", []))


def write_target(space_ids: list[str], explicit_target: str = "") -> str | None:
    """管理员写操作的单一目标：多选必须显式指定，绝不默认首空间。"""
    ids = [s for s in (space_ids or []) if s]
    if explicit_target:
        return explicit_target if explicit_target in ids else None
    return ids[0] if len(ids) == 1 else None
