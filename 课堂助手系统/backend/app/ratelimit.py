"""课程码限流：进程内滑动窗口 + 在线连接计数。

课堂服务是单进程 uvicorn，不引第三方限流依赖，内存计数就够。
4 位课程码只有 9000 种，不挡的话一台机器几分钟就能把全部课程码枚举一遍。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from .config import (CODE_LOOKUP_LIMIT, JOIN_CONCURRENT_PER_IP, JOIN_LIMIT_PER_IP,
                     JOIN_WINDOW_S)

class SlidingWindow:
    """一个 key 在 window_s 秒内最多放行 limit 次。"""

    def __init__(self, limit: int, window_s: float) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._ops = 0
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """记一次并返回是否放行。超限时不入窗口，避免越试锁越久。"""
        now = time.monotonic()
        with self._lock:
            dq = self._hits[key]
            while dq and now - dq[0] > self.window_s:
                dq.popleft()
            if len(dq) >= self.limit:
                return False
            dq.append(now)
            self._ops += 1
            if self._ops % 200 == 0:
                self._prune(now)
            return True

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            dq = self._hits.get(key)
            if not dq:
                return 0
            return max(1, int(self.window_s - (now - dq[0])))

    def _prune(self, now: float) -> None:
        dead = [k for k, dq in self._hits.items()
                if not dq or now - dq[-1] > self.window_s]
        for k in dead:
            self._hits.pop(k, None)


class JoinGuard:
    """加入课堂的两道闸：频率 + 同 IP 并发连接。"""

    def __init__(self) -> None:
        self.lookup = SlidingWindow(CODE_LOOKUP_LIMIT, JOIN_WINDOW_S)
        self.join = SlidingWindow(JOIN_LIMIT_PER_IP, JOIN_WINDOW_S)
        self._conns: dict[str, set[str]] = defaultdict(set)
        self._lock = threading.Lock()

    # ---------------------------------------------------------- 查码
    def lookup_ok(self, ip: str) -> bool:
        """只拦"查了不存在的码"。查到了就放行，正常学生不会被误伤。"""
        return self.lookup.hit(ip)

    # ---------------------------------------------------------- 加入
    def join_ok(self, ip: str, code: str, name: str) -> tuple[bool, str]:
        if not self.join.hit(ip):
            return False, f"加入太频繁，请 {self.join.retry_after(ip)} 秒后再试"
        key = f"{code}:{name}"
        with self._lock:
            first = key not in self._conns.get(ip, set())
            if first:
                if len(self._conns[ip]) >= JOIN_CONCURRENT_PER_IP:
                    return False, "这台设备同时开的课堂连接太多，请关掉多余的页面"
                self._conns[ip].add(key)
        return True, ""

    def release(self, ip: str, code: str, name: str) -> None:
        with self._lock:
            keys = self._conns.get(ip)
            if not keys:
                return
            keys.discard(f"{code}:{name}")
            if not keys:
                self._conns.pop(ip, None)

    def online_per_ip(self, ip: str) -> int:
        with self._lock:
            return len(self._conns.get(ip, set()))


guard = JoinGuard()


def client_ip(ws_or_request) -> str:
    """取真实来源 IP。本机部署不接反代，直接看 client.host。"""
    client = getattr(ws_or_request, "client", None)
    host = getattr(client, "host", None) if client else None
    return host or "127.0.0.1"
