"""端到端场景测试：断点续做、版本漂移、规则复核确认工作流。

仅依赖标准库，对运行中的后端发真实 HTTP 请求，保留真实请求瀑布。
运行：python3 -I tests/test_rule_resume_e2e.py [base_url]
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8011"
SIZE = 200

failures: list[str] = []


def encode_path(path: str) -> str:
    """对查询串中的非 ASCII 字符做百分号编码，路径部分保持原样。"""
    if "?" not in path:
        return path
    route, query = path.split("?", 1)
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    return route + "?" + urllib.parse.urlencode(pairs)


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def call(method: str, path: str, payload: dict | None = None, expect: int | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + encode_path(path), data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            body = json.loads(resp.read().decode())
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = json.loads(exc.read().decode())
        status = exc.code
    if expect is not None and status != expect:
        raise AssertionError(f"{method} {path} 期望 {expect}，实际 {status}：{body}")
    return status, body


def full_waterfall(rev: int | None, fail_second_page_first: bool) -> tuple[list, list[dict]]:
    """模拟前端顺序分页，返回请求瀑布与收集到的条目。"""
    waterfall: list[str] = []
    collected: list[dict] = []
    revision = rev
    page = 1
    while True:
        suffix = f"&revision={revision}" if revision is not None else ""
        waterfall.append(f"GET page={page}" + (f" rev={revision}" if revision else ""))
        status, body = call("GET", f"/api/rule_dict?page={page}&size={SIZE}{suffix}")
        if status == 503:
            waterfall.append(f"<- 503 page={page}（首次失败，保留已收记录）")
            if not fail_second_page_first or page != 2:
                raise AssertionError("非编排内的 503 故障")
            continue  # 恢复后重试同一页，不回退到第 1 页
        revision = body["revision"]
        collected.extend(body["items"])
        if len(collected) >= body["total"]:
            return waterfall, collected
        page += 1


def ids_of(items: list[dict]) -> list[int]:
    return [int(item["id"]) for item in items]


# --------------------------------------------------------------------------
# 场景一：第二页首次 503，断点续做，第 1 页不重复传输，401 条无缺无重
# --------------------------------------------------------------------------
print("== 场景一：第二页首次服务暂不可用，恢复后从有效进度接着加载 ==")
call("POST", "/api/test-scenario/reset", {}, 200)
call("POST", "/api/test-scenario/fail-page-once", {"module": "rule_dict", "page": 2}, 200)

waterfall, items = full_waterfall(rev=None, fail_second_page_first=True)
print("请求瀑布：")
for step in waterfall:
    print("   ", step)

ids = ids_of(items)
check("清单总数为 401", len(items) == 401, f"实际 {len(items)}")
check("编号无重复", len(set(ids)) == 401)
check("编号无缺失（恰为 1..401）", sorted(ids) == list(range(1, 402)))
page1_requests = [s for s in waterfall if s.startswith("GET page=1")]
check("第 1 页全程只传输一次", len(page1_requests) == 1, f"实际 {len(page1_requests)} 次")
check("第 2 页先失败后成功，未回退重拉第 1 页",
      any("503" in s for s in waterfall) and waterfall[-1].startswith("GET page=3"))

# 故障只生效一次：再次全量拉取不应再出现 503
waterfall2, items2 = full_waterfall(rev=None, fail_second_page_first=False)
check("故障仅注入一次，后续请求全部成功", not any("503" in s for s in waterfall2))
check("重拉结果同样完整", sorted(ids_of(items2)) == list(range(1, 402)))

# --------------------------------------------------------------------------
# 场景二：断连期间规则集合变化（移动 201 + 同名新增），两版各自自洽
# --------------------------------------------------------------------------
print("\n== 场景二：断连期间规则集合变化，恢复时可见版本提示且不混版 ==")
# 中断前：拿到第 1 页并记录版本
_, page1_before = call("GET", f"/api/rule_dict?page=1&size={SIZE}", expect=200)
old_rev = page1_before["revision"]
old_first_id = page1_before["items"][0]["id"]
check("中断前当前版本为 1", old_rev == 1, f"实际 {old_rev}")

# 断连期间：201 移到第一页，另一条不同规则复用同名
status, mutation = call("POST", "/api/test-scenario/mutate-rules",
                        {"move_rule_id": 201, "duplicate_name_of": 201}, expect=200)
new_rev = mutation["revision"]
dup_id = mutation["duplicate_rule_id"]
check("集合变化后版本号提升", new_rev == old_rev + 1, f"{old_rev} -> {new_rev}")
check("新增规则与 201 同名但编号不同", dup_id != 201)

# 恢复后不带版本：读到新版，能看到版本变化说明
_, fresh = call("GET", f"/api/rule_dict?page=1&size={SIZE}", expect=200)
check("无版本请求落到新版本", fresh["revision"] == new_rev)
check("新版携带变更说明", "201" in fresh["change_note"] and "复用名称" in fresh["change_note"])
check("新版第一页首位是被移动的 201", fresh["items"][0]["id"] == 201)
check("新版总数为 402", fresh["total"] == 402)

# 按中断前版本续读：旧快照仍可读、自洽，且标记 stale
_, old_p2 = call("GET", f"/api/rule_dict?page=2&size={SIZE}&revision={old_rev}", expect=200)
check("旧版本可继续续读", old_p2["revision"] == old_rev and old_p2.get("stale") is True)
check("旧版第二页仍是原顺序（不含被移动的扰动）",
      old_p2["items"][0]["id"] == 201 and len(old_p2["items"]) == 200)

# 把旧版三页拉全，验证自洽：401 条、无缺无重
old_all: list[dict] = []
for page in (1, 2, 3):
    _, body = call("GET", f"/api/rule_dict?page={page}&size={SIZE}&revision={old_rev}", expect=200)
    old_all.extend(body["items"])
check("旧版快照自洽：401 条无缺无重",
      sorted(ids_of(old_all)) == list(range(1, 402)))

# 新版拉全：402 条，201 与同名新规则各自独立
new_all: list[dict] = []
page = 1
while True:
    _, body = call("GET", f"/api/rule_dict?page={page}&size={SIZE}", expect=200)
    new_all.extend(body["items"])
    if len(new_all) >= body["total"]:
        break
    page += 1
new_ids = ids_of(new_all)
check("新版快照自洽：402 条无重复", len(new_all) == 402 and len(set(new_ids)) == 402)
same_name = [r for r in new_all if r["规则名称"] == mutation["duplicate_name"]]
check("同名规则有两条且编号不同", {r["id"] for r in same_name} == {201, dup_id})

# 按中断前编号复核：带 revision=1 取 201，必须是旧正文，不落到同名新规则
_, rule201_old = call("GET", f"/api/rule_dict/201?revision={old_rev}", expect=200)
_, rule201_new = call("GET", "/api/rule_dict/201", expect=200)
_, rule_dup = call("GET", f"/api/rule_dict/{dup_id}", expect=200)
check("按编号+旧版本取到的是 201 旧正文", rule201_old["id"] == 201 and rule201_old["revision"] == old_rev)
check("同名不会让复核落到新增规则", rule201_old["附注"] != rule_dup["附注"])
check("现行版本取到的是 201 新正文", rule201_new["id"] == 201 and rule201_new["revision"] == new_rev)

# --------------------------------------------------------------------------
# 场景三：版本确认待办 —— 归属、回执、权限、两种处置、历史回查
# --------------------------------------------------------------------------
print("\n== 场景三：规则版本确认的待办归属、回执与生效版本控制 ==")
# 中断前选中规则 201（旧版），在规则版本页发起一次版本确认
status, confirmation = call("POST", "/api/rule-review/confirmations", {
    "rule_id": 201, "revision": old_rev,
    "requester": "复核员甲", "requester_role": "法务审查员",
    "note": "中断前选中的规则编号 201，请确认版本",
}, expect=200)
record_id = confirmation["id"]
check("待办归属发起人", confirmation["requester"] == "复核员甲")
check("待办初始状态为待受理", confirmation["status"] == "待受理")
check("待办固化旧版正文", confirmation["rule_body"]["id"] == 201
      and confirmation["rule_body"]["附注"] == rule201_old["附注"])

# 确认尚未受理时，负责人发布同编号更正版本
status, correction = call("POST", "/api/test-scenario/publish-correction?rule_id=201",
                          None, expect=200)
corr_rev = correction["revision"]
check("更正版本再次提升版本号", corr_rev == new_rev + 1)

# 无确认权限的角色不能影响现行版本
status, denied = call("POST", f"/api/rule-review/confirmations/{record_id}/accept",
                      {"actor": "复核员甲", "role": "法务审查员"}, expect=403)
check("无权角色受理被拒绝", "无权确认" in str(denied))

# 有权限但依据版本已过期：不能直接受理
status, drift = call("POST", f"/api/rule-review/confirmations/{record_id}/accept",
                     {"actor": "负责人乙", "role": "规则负责人"}, expect=409)
check("旧版待办不能直接覆盖现行版本", drift["detail"]["code"] == "REVISION_DRIFT")

# ---- 策略 A：保留旧版待办，仅作历史复核收尾 ----
status, kept = call("POST", f"/api/rule-review/confirmations/{record_id}/keep-historical",
                    {"actor": "负责人乙", "role": "规则负责人"}, expect=200)
check("策略A：旧版待办转为历史复核收尾", kept["status"] == "历史复核收尾")
check("历史收尾待办不可再受理",
      call("POST", f"/api/rule-review/confirmations/{record_id}/accept",
           {"actor": "负责人乙", "role": "规则负责人"}, expect=409)[0] == 409)

# 版本页刷新查看历史：可回查当时选中的编号与正文
status, history = call("GET", "/api/rule-review/rules/201/history", expect=200)
snapshot_revs = [s["revision"] for s in history["snapshots"]]
check("版本页保留各版快照", sorted(snapshot_revs) == [1, 2, 3])
old_snapshot = next(s for s in history["snapshots"] if s["revision"] == old_rev)
check("历史可回查中断时编号 201 的旧正文",
      old_snapshot["rule_body"]["附注"] == confirmation["rule_body"]["附注"])
check("版本页能查到这笔确认痕迹",
      any(c["id"] == record_id and c["status"] == "历史复核收尾"
          for c in history["confirmations"]))
check("现行版本仍是更正版", history["current_revision"] == corr_rev
      and history["current_rule"]["生效版本"] == "V-CORRECT")

# 回执包含归属与状态
status, receipt = call("GET", f"/api/rule-review/confirmations/{record_id}/receipt", expect=200)
check("确认回执含编号、版本、发起人、状态",
      receipt["receipt"]["receipt_no"] == f"RCPT-{record_id:04d}"
      and receipt["receipt"]["revision"] == old_rev
      and receipt["receipt"]["requester"] == "复核员甲"
      and receipt["receipt"]["status"] == "历史复核收尾")

# ---- 策略 B：退回发起人，看过更正正文后另作确认 ----
status, confirmation_b = call("POST", "/api/rule-review/confirmations", {
    "rule_id": 201, "revision": old_rev,
    "requester": "复核员丙", "requester_role": "法务审查员",
}, expect=200)
rid_b = confirmation_b["id"]
status, returned = call("POST", f"/api/rule-review/confirmations/{rid_b}/return",
                        {"actor": "负责人乙", "role": "规则负责人"}, expect=200)
check("策略B：待办退回发起人", returned["status"] == "已退回发起人"
      and returned["confirmer"] == "负责人乙")

status, reconfirmed = call("POST", f"/api/rule-review/confirmations/{rid_b}/reconfirm",
                           {"requester": "复核员丙", "note": "已阅更正正文，重新确认"}, expect=200)
rid_c = reconfirmed["id"]
check("重新确认按现行更正版本发起", reconfirmed["revision"] == corr_rev)
check("新待办正文取自更正版", reconfirmed["rule_body"]["生效版本"] == "V-CORRECT")
check("原退回待办已关闭",
      call("GET", f"/api/rule-review/confirmations/{rid_b}/receipt", expect=200)[1]["status"]
      == "已关闭")

# 只有有权确认新版本的人才能让现行版本生效
status, accepted = call("POST", f"/api/rule-review/confirmations/{rid_c}/accept",
                        {"actor": "负责人乙", "role": "规则负责人"}, expect=200)
check("有权角色受理后状态为已确认", accepted["status"] == "已确认"
      and accepted["confirmer_role"] == "规则负责人")
status, history2 = call("GET", "/api/rule-review/rules/201/history", expect=200)
check("历史同时回查两笔确认与全部版本正文",
      len(history2["confirmations"]) >= 3
      and all(s["rule_body"]["id"] == 201 for s in history2["snapshots"]))

# 待办归属列表：按状态过滤
_, open_items = call("GET", "/api/rule-review/confirmations?status=待受理", expect=200)
check("待受理列表不再包含已处置项", all(c["id"] not in (record_id, rid_b, rid_c)
                                          for c in open_items))

print("\n" + ("全部场景通过 ✅" if not failures else f"失败 {len(failures)} 项：{failures}"))
sys.exit(1 if failures else 0)
