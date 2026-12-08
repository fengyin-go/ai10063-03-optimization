"""联调场景控制：故障注入与规则集合变更，仅用于本地/测试环境。

生产环境不应暴露这些接口；它们让“第二页首次返回服务暂不可用”“断连期间
规则被移动且出现同名规则”等时序场景可以稳定复现，而无需真的断网。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass
class ScenarioState:
    # 模块 key -> 下一次请求该页码时失败一次，随后自动解除
    fail_once: dict[tuple[str, int], int] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def arm_page_failure(self, module: str, page: int) -> None:
        with self.lock:
            self.fail_once[(module, page)] = self.fail_once.get((module, page), 0) + 1

    def consume_page_failure(self, module: str, page: int) -> bool:
        """命中则消费一次故障并返回 True；同一页只失败首次请求。"""
        with self.lock:
            key = (module, page)
            remaining = self.fail_once.get(key, 0)
            if remaining <= 0:
                return False
            remaining -= 1
            if remaining:
                self.fail_once[key] = remaining
            else:
                self.fail_once.pop(key, None)
            return True

    def reset(self) -> None:
        with self.lock:
            self.fail_once.clear()


scenario = ScenarioState()
