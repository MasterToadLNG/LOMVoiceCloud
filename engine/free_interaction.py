# -*- coding: utf-8 -*-
"""自由互动描述的单次触发门控。"""
import re
import threading


def normalized_key(text):
    return re.sub(r'\s+', ' ', str(text or '')).strip()


class PlaybackOnce:
    """当前配音进程内，同一自由互动文本只接受一次。"""

    def __init__(self):
        self._seen = set()
        self._lock = threading.Lock()

    def accept(self, text):
        key = normalized_key(text)
        if not key:
            return False
        with self._lock:
            if key in self._seen:
                return False
            self._seen.add(key)
            return True

    def clear(self):
        with self._lock:
            self._seen.clear()
