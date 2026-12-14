# -*- coding: utf-8 -*-
"""Small bounded runtime caches used by the long-running voice worker."""
from collections import OrderedDict
import threading
import time


class BoundedLRU:
    def __init__(self, max_entries=256):
        self.max_entries = max(1, int(max_entries))
        self._data = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key, default=None):
        with self._lock:
            if key not in self._data:
                return default
            value = self._data.pop(key)
            self._data[key] = value
            return value

    def pop(self, key, default=None):
        with self._lock:
            return self._data.pop(key, default)

    def set(self, key, value):
        with self._lock:
            self._data.pop(key, None)
            self._data[key] = value
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def clear(self):
        with self._lock:
            self._data.clear()

    def __len__(self):
        with self._lock:
            return len(self._data)


def prune_completed_claims(claims, lock, ttl=30.0, now=None):
    """Drop completed generation claims after their short reuse window."""
    current = time.time() if now is None else float(now)
    removed = 0
    with lock:
        for key, claim in list(claims.items()):
            event = claim.get('event')
            if event is None or not event.is_set():
                continue
            finished_at = float(claim.get('finished_at') or 0.0)
            if finished_at and current - finished_at > float(ttl):
                claims.pop(key, None)
                removed += 1
    return removed


def wait_for_claim_result(claim, timeout=45.0):
    """Return ready/retry/timeout for a shared generation claim.

    预读任务可能因窗口推进而被取消；等待中的实时请求不能把这种
    claim 当成“已有结果”后静默跳过，否则当前台词会没有音频。
    """
    event = (claim or {}).get('event')
    if event is None:
        return 'retry'
    if not event.wait(float(timeout)):
        return 'timeout'
    if claim.get('error') is not None or claim.get('result') is None:
        return 'retry'
    return 'ready'
