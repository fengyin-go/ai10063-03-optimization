"""联调场景路由：编排断网故障与断连期间的规则集合变更。

仅用于本地与自动化场景，不承载生产业务逻辑。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.rule_catalog import rule_catalog
from app.scenario import scenario
from app.store import store

router = APIRouter(prefix="/api/test-scenario", tags=["联调场景"])


class FailPagePayload(BaseModel):
    module: str = "rule_dict"
    page: int


class MutateRulesPayload(BaseModel):
    # 被移动到第一页的规则编号（场景中为 201）。
    move_rule_id: int = 201
    # 复用同名规则时，新规则借用哪条既有规则的名称。
    duplicate_name_of: int = 201


@router.post("/fail-page-once")
def arm_page_failure(payload: FailPagePayload) -> dict[str, Any]:
    """让该模块该页的下一次请求返回 503，仅一次，重试即恢复。"""
    scenario.arm_page_failure(payload.module, payload.page)
    return {"ok": True, "armed": {"module": payload.module, "page": payload.page}}


@router.post("/mutate-rules")
def mutate_rules_during_disconnect(payload: MutateRulesPayload) -> dict[str, Any]:
    """模拟断连期间规则集合变化：

    1. 把指定编号规则移动到第一页最前；
    2. 新增一条不同规则，复用被移动规则的名称（名称重复、id 不同）；
    变更后规则目录提升一个 revision，旧快照保持可读。
    """
    with store.edit("rule_dict"):
        rows = store.rows("rule_dict")
        target = next((row for row in rows if int(row["id"]) == payload.move_rule_id), None)
        if target is None:
            return {"ok": False, "message": f"规则 {payload.move_rule_id} 不存在"}
        name_source = next(
            (row for row in rows if int(row["id"]) == payload.duplicate_name_of), target
        )
        duplicated_name = name_source["规则名称"]
        rows.remove(target)
        rows.insert(0, target)
        new_id = max(int(row["id"]) for row in rows) + 1
        new_rule = {
            "id": new_id,
            "规则名称": duplicated_name,
            "适用类别": target.get("适用类别", ""),
            "生效日期": "2026-12-08",
            "登记编号": f"RULE-{new_id:04d}",
            "负责人": "法务部",
            "生效版本": "V2.0",
            "附注": f"断连期间新增，复用规则 {payload.duplicate_name_of} 的名称，编号独立",
            "status": "已确认",
            "pending": False,
            "abnormal": False,
        }
        rows.append(new_rule)
    snapshot = rule_catalog.bump_from_store(
        change_note=(
            f"规则 {payload.move_rule_id} 移至第一页；新增规则 {new_id} "
            f"复用名称「{duplicated_name}」"
        )
    )
    return {
        "ok": True,
        "revision": snapshot.revision,
        "moved_rule_id": payload.move_rule_id,
        "duplicate_rule_id": new_id,
        "duplicate_name": duplicated_name,
        "total": snapshot.total,
    }


@router.post("/publish-correction")
def publish_correction(rule_id: int = 201) -> dict[str, Any]:
    """模拟负责人对同编号规则发布更正版本（正文更新并提升 revision）。"""
    with store.edit("rule_dict"):
        rows = store.rows("rule_dict")
        target = next((row for row in rows if int(row["id"]) == rule_id), None)
        if target is None:
            return {"ok": False, "message": f"规则 {rule_id} 不存在"}
        target["附注"] = f"负责人更正版正文，发布于 2026-12-08；原附注：{target.get('附注', '')}"
        target["生效版本"] = "V-CORRECT"
    snapshot = rule_catalog.bump_from_store(
        change_note=f"负责人发布规则 {rule_id} 的更正版本"
    )
    rule = snapshot.find(rule_id)
    return {"ok": True, "revision": snapshot.revision, "rule_id": rule_id, "rule": rule}


@router.get("/state")
def scenario_state() -> dict[str, Any]:
    return {
        "current_revision": rule_catalog.current_revision,
        "total": rule_catalog.current().total,
        "pending_failures": sorted(k[1] for k in scenario.fail_once),
    }


@router.post("/reset")
def reset_scenario() -> dict[str, Any]:
    scenario.reset()
    return {"ok": True}
