"""审查规则目录：带版本号的不可变快照与可恢复分页。

审查规则清单在翻页过程中可能被他人修改（移动顺序、新增同名规则等）。
为支持断点续做且不把两个版本的分页拼成一份清单，这里为每次规则集合
变化生成一个不可变快照（revision），分页接口既可读当前版本，也可凭
中断时记录的 revision 续读旧版本，两者各自自洽。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from app.store import store


class RevisionMissing(LookupError):
    """调用方持有的版本号在服务端已经过期且无快照可续读。"""


@dataclass
class RuleSnapshot:
    revision: int
    # 快照内规则按稳定顺序排列，id 唯一；同名校验只在单版本内进行。
    rules: list[dict[str, Any]]
    # 变更摘要，供前端向用户说明“版本发生了什么变化”。
    change_note: str
    _by_id: dict[int, dict[str, Any]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._by_id = {int(rule["id"]): rule for rule in self.rules}

    @property
    def total(self) -> int:
        return len(self.rules)

    def page(self, page: int, size: int) -> list[dict[str, Any]]:
        start = (page - 1) * size
        return [dict(rule) for rule in self.rules[start:start + size]]

    def find(self, rule_id: int) -> dict[str, Any] | None:
        rule = self._by_id.get(rule_id)
        return dict(rule) if rule is not None else None


class RuleCatalog:
    """持有审查规则各历史快照，写操作统一经过 bump 生成新版本。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._snapshots: dict[int, RuleSnapshot] = {}
        self._current_revision = 0
        self._bootstrap()

    # -- 版本管理 ----------------------------------------------------------

    def _bootstrap(self) -> None:
        with self._lock:
            if self._snapshots:
                return
            self._bump(self._load_live_rules(), change_note="初始规则集合")

    @staticmethod
    def _load_live_rules() -> list[dict[str, Any]]:
        """从内存仓库读取现行规则，保留仓库中的业务顺序。

        规则被移动（如移到第一页）会改变仓库顺序，快照必须如实保留；
        种子数据本身已按编号稳定排列，无需再排序，否则移动会被抹掉。
        """
        return [dict(row) for row in store.rows("rule_dict")]

    def _bump(self, rules: list[dict[str, Any]], change_note: str) -> RuleSnapshot:
        snapshot = RuleSnapshot(
            revision=self._current_revision + 1,
            rules=rules,
            change_note=change_note,
        )
        self._current_revision = snapshot.revision
        self._snapshots[snapshot.revision] = snapshot
        return snapshot

    def bump_from_store(self, change_note: str) -> RuleSnapshot:
        """规则仓库发生一次业务变更后，据此生成新快照并提升当前版本。"""
        with self._lock:
            return self._bump(self._load_live_rules(), change_note)

    @property
    def current_revision(self) -> int:
        return self._current_revision

    def current(self) -> RuleSnapshot:
        return self._snapshots[self._current_revision]

    def get(self, revision: int) -> RuleSnapshot:
        try:
            return self._snapshots[revision]
        except KeyError as exc:
            raise RevisionMissing(revision) from exc

    def revisions(self) -> list[int]:
        """返回仍保留的全部快照版本号，按从新到旧排列。"""
        return sorted(self._snapshots, reverse=True)

    # -- 可恢复分页 --------------------------------------------------------

    def paginate(
        self, *, page: int, size: int, revision: int | None
    ) -> tuple[RuleSnapshot, list[dict[str, Any]]]:
        """返回快照与该页数据；revision 为空时读当前版本。

        旧版本只要快照仍在就继续可读，保证中断恢复不会与新版本混页。
        """
        with self._lock:
            snapshot = self.current() if revision is None else self.get(revision)
            return snapshot, snapshot.page(page, size)

    def find_rule(self, rule_id: int, revision: int | None = None) -> dict[str, Any] | None:
        """按编号定位规则正文；指定版本时取该版本快照，绝不按名称匹配。"""
        with self._lock:
            snapshot = self.current() if revision is None else self.get(revision)
            return snapshot.find(rule_id)


rule_catalog = RuleCatalog()
