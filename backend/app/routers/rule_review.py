"""规则复核工作流路由：版本确认、待办处置、回执与版本页历史。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.rule_review import rule_review

router = APIRouter(prefix="/api/rule-review", tags=["规则复核"])


class OpenConfirmationPayload(BaseModel):
    rule_id: int
    revision: int
    requester: str
    requester_role: str
    note: str = ""


class ActorPayload(BaseModel):
    actor: str
    role: str


class ReconfirmPayload(BaseModel):
    requester: str
    note: str = ""


@router.post("/confirmations")
def open_confirmation(payload: OpenConfirmationPayload) -> dict[str, Any]:
    return rule_review.open_confirmation(
        rule_id=payload.rule_id,
        revision=payload.revision,
        requester=payload.requester,
        requester_role=payload.requester_role,
        note=payload.note,
    )


@router.post("/confirmations/{record_id}/accept")
def accept_confirmation(record_id: int, payload: ActorPayload) -> dict[str, Any]:
    return rule_review.confirm(
        record_id=record_id, confirmer=payload.actor, confirmer_role=payload.role
    )


@router.post("/confirmations/{record_id}/keep-historical")
def keep_historical(record_id: int, payload: ActorPayload) -> dict[str, Any]:
    return rule_review.keep_as_historical(
        record_id=record_id, actor=payload.actor, actor_role=payload.role
    )


@router.post("/confirmations/{record_id}/return")
def return_confirmation(record_id: int, payload: ActorPayload) -> dict[str, Any]:
    return rule_review.return_to_requester(
        record_id=record_id, actor=payload.actor, actor_role=payload.role
    )


@router.post("/confirmations/{record_id}/reconfirm")
def reconfirm(record_id: int, payload: ReconfirmPayload) -> dict[str, Any]:
    return rule_review.reconfirm_after_return(
        record_id=record_id, requester=payload.requester, note=payload.note
    )


@router.get("/confirmations")
def list_confirmations(
    rule_id: int | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    return rule_review.list_records(rule_id=rule_id, status=status)


@router.get("/confirmations/{record_id}/receipt")
def confirmation_receipt(record_id: int) -> dict[str, Any]:
    return rule_review.receipt(record_id)


@router.get("/rules/{rule_id}/history")
def rule_version_history(rule_id: int) -> dict[str, Any]:
    return rule_review.version_page_history(rule_id)
