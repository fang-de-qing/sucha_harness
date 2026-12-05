"""离线固定样例存储，仅供自检和评测；在线业务使用 MySQL。"""

from __future__ import annotations

import json
from pathlib import Path

from app.config.settings import settings
from app.model.contracts import KnowledgeItem


class KnowledgeStore:
    """一个进程一个实例，读时加载、写时落盘。不缓存跨进程状态。"""

    def __init__(self, path: Path | None = None):
        self.path = path or settings.paths.knowledge_file
        self._items: list[KnowledgeItem] | None = None

    def load(self) -> list[KnowledgeItem]:
        if self._items is None:
            with self.path.open(encoding="utf-8") as f:
                self._items = json.load(f)
            self._normalize(self._items)
        return self._items

    @staticmethod
    def _normalize(items: list[KnowledgeItem]) -> None:
        """读入时的统一结构守门：手工维护的离线样例条目在这里补齐派生字段。

        目前只补 created_at（早期条目没有）；字段再增加时按同样方式在这里兜底。
        只改内存不落盘——避免"读一次就悄悄写文件"的意外行为。
        """
        for item in items:
            if not item.get("created_at"):
                item["created_at"] = f"{item.get('effective_date', '1970-01-01')}T09:00:00"

    def reload(self) -> list[KnowledgeItem]:
        """回归复测前必须调用：确保读到的是更新后的知识，不是进程里的旧快照。"""
        self._items = None
        return self.load()

    def save(self) -> None:
        assert self._items is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as f:
            json.dump(self._items, f, ensure_ascii=False, indent=2)

    def by_id(self, item_id: str) -> KnowledgeItem | None:
        return next((i for i in self.load() if i["id"] == item_id), None)

    def update_status(self, item_id: str, new_status: str) -> bool:
        """把某条知识的 status 改掉（active→deprecated 等）。返回是否命中。"""
        item = self.by_id(item_id)
        if item is None:
            return False
        item["status"] = new_status  # type: ignore[assignment]
        self.save()
        return True



_store = KnowledgeStore()


def get_store(path: Path | None = None) -> KnowledgeStore:
    """默认返回单例；传 path 时返回独立实例（测试用临时库，不污染样例库）。"""
    return KnowledgeStore(path) if path is not None else _store
