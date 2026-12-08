"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.rule_catalog import RevisionMissing, rule_catalog
from app.scenario import scenario
from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult, VersionedPageResult
from app.services import service_for

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


def _versioned_page(
    *, page: int, size: int, revision: int | None
) -> dict[str, Any]:
    """审查规则走版本化快照分页，保证断点续做不跨版本混页。"""
    try:
        snapshot, items = rule_catalog.paginate(page=page, size=size, revision=revision)
    except RevisionMissing as exc:
        current = rule_catalog.current()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "REVISION_MISSING",
                "message": f"版本 {exc.args[0]} 已不在服务端保留范围，请重新载入新版本",
                "current_revision": current.revision,
                "change_note": current.change_note,
            },
        )
    result: dict[str, Any] = {
        "items": items,
        "total": snapshot.total,
        "page": page,
        "size": size,
        "revision": snapshot.revision,
        "current_revision": rule_catalog.current_revision,
        "change_note": snapshot.change_note,
    }
    if revision is not None and snapshot.revision != rule_catalog.current_revision:
        # 正在续读旧版本：明确告知当前集合已变，前端据此提示版本变化。
        result["stale"] = True
    # 用版本化契约做一次形状校验，再以 dict 返回（路由未声明 response_model）。
    return VersionedPageResult(**result).model_dump()


@router.get("/{module}")
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
    revision: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    # 故障注入：被编排为“第二页首次请求服务暂不可用”，重试即恢复。
    if scenario.consume_page_failure(module, page):
        raise HTTPException(status_code=503, detail="服务暂不可用，请稍后重试")

    if module == "rule_dict" and not keyword and not status:
        filters = {
            key: value.strip()
            for key, value in request.query_params.items()
            if key in service_for(module).LIST_FIELDS and value.strip()
        }
        if not filters:
            return _versioned_page(page=page, size=size, revision=revision)

    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    # 路由未声明 response_model（版本化分支要带额外字段），这里显式序列化为 dict。
    return PageResult(items=items, total=total, page=page, size=size).model_dump()


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(
    module: str, entry_id: int, revision: int | None = Query(default=None, ge=1)
) -> dict[str, Any]:
    # 审查规则复核按“编号 + 中断时版本”定位，重名规则不会落到后来新增的条目上。
    if module == "rule_dict":
        try:
            entry = rule_catalog.find_rule(entry_id, revision)
        except RevisionMissing as exc:
            current = rule_catalog.current()
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "REVISION_MISSING",
                    "message": f"版本 {exc.args[0]} 已不在服务端保留范围",
                    "current_revision": current.revision,
                    "change_note": current.change_note,
                },
            )
        if entry is None:
            raise HTTPException(
                status_code=404, detail=f"审查规则 {entry_id} 在该版本中不存在或已归档"
            )
        entry = dict(entry)
        entry["revision"] = rule_catalog.get(revision).revision if revision else rule_catalog.current_revision
        return entry
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    if module == "rule_dict":
        rule_catalog.bump_from_store(change_note="新增审查规则")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    entry, message = service.run_action(entry_id, payload.action.strip())
    if module == "rule_dict" and entry is not None:
        rule_catalog.bump_from_store(change_note=f"规则 {entry_id} 执行动作 {payload.action.strip()}")
    return ActionResult(ok=entry is not None, message=message, entry=entry)
