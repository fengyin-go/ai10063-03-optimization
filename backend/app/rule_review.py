"""规则复核与版本确认工作流。

围绕“中断前选中的规则编号”提供可追溯的确认流程：

- 复核发起时按编号 + 版本快照固化规则正文，即使之后出现同名规则，
  也不会落到后来新增的条目；
- 每笔确认都有待办归属（发起人/确认人）和确认回执；
- 更正版本发布时，未受理的旧版确认有两种合规处置：
  保留为历史复核收尾，或退回发起人重新确认；
- 只有具备确认权限的角色能影响现行版本；规则版本页的历史始终可按
  编号回查当时正文。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from app.rule_catalog import RevisionMissing, rule_catalog

# 只有这些角色有权确认新版本并影响现行版本。
CONFIRMER_ROLES = {"规则负责人", "法务主管"}

# 待办状态机。
STATUS_OPEN = "待受理"
STATUS_HISTORICAL = "历史复核收尾"
STATUS_RETURNED = "已退回发起人"
STATUS_CONFIRMED = "已确认"
STATUS_CLOSED = "已关闭"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class ConfirmationRecord:
    id: int
    rule_id: int
    revision: int
    rule_name: str
    rule_body: dict[str, Any]
    requester: str
    requester_role: str
    confirmer: str | None = None
    confirmer_role: str | None = None
    status: str = STATUS_OPEN
    note: str = ""
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    events: list[dict[str, str]] = field(default_factory=list)

    def touch(self, event: str, actor: str) -> None:
        self.updated_at = _now()
        self.events.append({"at": self.updated_at, "event": event, "actor": actor})

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "rule_id": self.rule_id,
            "revision": self.revision,
            "rule_name": self.rule_name,
            "rule_body": self.rule_body,
            "requester": self.requester,
            "requester_role": self.requester_role,
            "confirmer": self.confirmer,
            "confirmer_role": self.confirmer_role,
            "status": self.status,
            "note": self.note,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "events": list(self.events),
        }


class RuleReviewService:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: list[ConfirmationRecord] = []
        self._seq = 0

    # -- 发起复核：按中断前编号与版本固化正文 ------------------------------

    def open_confirmation(
        self, *, rule_id: int, revision: int, requester: str, requester_role: str, note: str = ""
    ) -> dict[str, Any]:
        with self._lock:
            try:
                rule = rule_catalog.find_rule(rule_id, revision)
            except RevisionMissing:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "REVISION_MISSING",
                        "message": f"版本 {revision} 已不在服务端保留范围，无法按旧版发起复核",
                        "current_revision": rule_catalog.current_revision,
                    },
                )
            if rule is None:
                raise HTTPException(
                    status_code=404, detail=f"审查规则 {rule_id} 在版本 {revision} 中不存在"
                )
            self._seq += 1
            record = ConfirmationRecord(
                id=self._seq,
                rule_id=rule_id,
                revision=revision,
                rule_name=str(rule.get("规则名称", "")),
                # 固化正文快照：后续同名新增规则不会污染这笔复核。
                rule_body=rule,
                requester=requester,
                requester_role=requester_role,
                note=note,
            )
            record.touch("发起版本确认", requester)
            self._records.append(record)
            return record.to_dict()

    # -- 确认受理：权限校验，且只能影响当前生效版本 ------------------------

    def confirm(self, *, record_id: int, confirmer: str, confirmer_role: str) -> dict[str, Any]:
        with self._lock:
            record = self._find(record_id)
            if confirmer_role not in CONFIRMER_ROLES:
                raise HTTPException(
                    status_code=403,
                    detail=f"角色 {confirmer_role} 无权确认新版本，仅 {sorted(CONFIRMER_ROLES)} 可受理",
                )
            if record.status != STATUS_OPEN:
                raise HTTPException(
                    status_code=409,
                    detail=f"待办当前状态为 {record.status}，不能再受理确认",
                )
            current_revision = rule_catalog.current_revision
            if record.revision != current_revision:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "REVISION_DRIFT",
                        "message": (
                            f"确认所依据的版本 {record.revision} 已不是现行版本 "
                            f"{current_revision}，请先选择历史收尾或退回发起人"
                        ),
                        "record_revision": record.revision,
                        "current_revision": current_revision,
                    },
                )
            record.confirmer = confirmer
            record.confirmer_role = confirmer_role
            record.status = STATUS_CONFIRMED
            record.touch("确认受理，现行版本生效", confirmer)
            return record.to_dict()

    # -- 更正版本发布后的两种处置 ------------------------------------------

    def keep_as_historical(self, *, record_id: int, actor: str, actor_role: str) -> dict[str, Any]:
        """策略一：旧版待确认保留，仅作历史复核收尾，不影响现行版本。"""
        with self._lock:
            record = self._find(record_id)
            if actor_role not in CONFIRMER_ROLES:
                raise HTTPException(status_code=403, detail="无权处置版本确认待办")
            if record.status != STATUS_OPEN:
                raise HTTPException(status_code=409, detail=f"待办状态 {record.status} 不可转为历史收尾")
            record.status = STATUS_HISTORICAL
            record.touch("更正版本已发布，旧版确认保留为历史复核收尾", actor)
            return record.to_dict()

    def return_to_requester(self, *, record_id: int, actor: str, actor_role: str) -> dict[str, Any]:
        """策略二：退回发起人，待其看过更正正文后另作确认。"""
        with self._lock:
            record = self._find(record_id)
            if actor_role not in CONFIRMER_ROLES:
                raise HTTPException(status_code=403, detail="无权处置版本确认待办")
            if record.status != STATUS_OPEN:
                raise HTTPException(status_code=409, detail=f"待办状态 {record.status} 不可退回")
            record.status = STATUS_RETURNED
            record.confirmer = actor
            record.confirmer_role = actor_role
            record.touch("更正版本已发布，确认退回发起人重作", actor)
            return record.to_dict()

    def reconfirm_after_return(
        self, *, record_id: int, requester: str, note: str = ""
    ) -> dict[str, Any]:
        """发起人查看更正正文后，按现行版本重新发起一笔确认。"""
        with self._lock:
            previous = self._find(record_id)
            if previous.status != STATUS_RETURNED:
                raise HTTPException(status_code=409, detail="只有已退回的待办可以重新确认")
            current_revision = rule_catalog.current_revision
            rule = rule_catalog.find_rule(previous.rule_id, current_revision)
            if rule is None:
                raise HTTPException(status_code=404, detail="该编号规则在现行版本中不存在")
            self._seq += 1
            record = ConfirmationRecord(
                id=self._seq,
                rule_id=previous.rule_id,
                revision=current_revision,
                rule_name=str(rule.get("规则名称", "")),
                rule_body=rule,
                requester=requester,
                requester_role=previous.requester_role,
                note=note or "查看更正正文后重新确认",
            )
            record.touch(f"承接退回待办 {record_id} 重新发起", requester)
            previous.touch("发起人按现行版本另作确认", requester)
            previous.status = STATUS_CLOSED
            self._records.append(record)
            return record.to_dict()

    # -- 查询：待办归属、回执、版本页历史 ----------------------------------

    def list_records(self, *, rule_id: int | None = None, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            records = reversed(list(self._records))
            result = []
            for record in records:
                if rule_id is not None and record.rule_id != rule_id:
                    continue
                if status and record.status != status:
                    continue
                result.append(record.to_dict())
            return result

    def receipt(self, record_id: int) -> dict[str, Any]:
        with self._lock:
            record = self._find(record_id)
            payload = record.to_dict()
            payload["receipt"] = {
                "receipt_no": f"RCPT-{record.id:04d}",
                "rule_id": record.rule_id,
                "revision": record.revision,
                "requester": record.requester,
                "confirmer": record.confirmer,
                "status": record.status,
                "issued_at": record.updated_at,
            }
            return payload

    def version_page_history(self, rule_id: int) -> dict[str, Any]:
        """规则版本页：按编号回查各版本正文与全部确认痕迹。"""
        with self._lock:
            history = []
            # 快照内正文（当前版本 + 仍保留的历史版本）。
            for snapshot_revision in rule_catalog.revisions():
                rule = rule_catalog.get(snapshot_revision).find(rule_id)
                if rule is None:
                    continue
                history.append({
                    "kind": "rule_snapshot",
                    "rule_id": rule_id,
                    "revision": snapshot_revision,
                    "rule_name": rule.get("规则名称"),
                    "rule_body": rule,
                    "is_current": snapshot_revision == rule_catalog.current_revision,
                })
            confirmations = [
                record.to_dict() for record in reversed(self._records)
                if record.rule_id == rule_id
            ]
            current_rule = rule_catalog.find_rule(rule_id)
            return {
                "rule_id": rule_id,
                "current_revision": rule_catalog.current_revision,
                "current_rule": current_rule,
                "snapshots": history,
                "confirmations": confirmations,
            }

    def reset(self) -> None:
        with self._lock:
            self._records.clear()
            self._seq = 0

    def _find(self, record_id: int) -> ConfirmationRecord:
        record = next((item for item in self._records if item.id == record_id), None)
        if record is None:
            raise HTTPException(status_code=404, detail=f"确认待办 {record_id} 不存在")
        return record


rule_review = RuleReviewService()
