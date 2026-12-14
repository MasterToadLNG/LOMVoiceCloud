# -*- coding: utf-8 -*-
"""按 Breeze 官方计费规则估算积分，并统计本次配音会话消耗。

规则：CJK 字符 2 billable units，其他字符 1，10 units = 1 credit。
这里只做本地即时估算；最终账单以 Breeze usage/balance API 为准。
"""
import threading
import time


CJK_RANGES = (
    (0x3400, 0x4DBF),    # CJK Extension A
    (0x4E00, 0x9FFF),    # CJK Unified Ideographs
    (0xF900, 0xFAFF),    # CJK Compatibility Ideographs
    (0x20000, 0x2FA1F),  # CJK Extension B-F and compatibility supplement
    (0x3040, 0x309F),    # Hiragana
    (0x30A0, 0x30FF),    # Katakana
    (0x31F0, 0x31FF),    # Katakana Phonetic Extensions
    (0x1100, 0x11FF),    # Hangul Jamo
    (0x3130, 0x318F),    # Hangul Compatibility Jamo
    (0xAC00, 0xD7AF),    # Hangul Syllables
)


def is_cjk_char(char):
    codepoint = ord(char)
    return any(start <= codepoint <= end for start, end in CJK_RANGES)


def billable_units(text):
    """返回 Breeze 的加权字符单位。"""
    text = str(text or '')
    cjk_count = sum(1 for char in text if is_cjk_char(char))
    return cjk_count * 2 + (len(text) - cjk_count)


def credits_for_text(text):
    """返回按官方公式估算的积分。"""
    return billable_units(text) / 10.0


class SessionMeter:
    """线程安全的本次配音会话积分统计。"""

    def __init__(self, started_at=None):
        self.started_at = float(started_at if started_at is not None else time.time())
        self._lock = threading.Lock()
        self.generated_count = 0
        self.cache_hits = 0
        self.reused_requests = 0
        self.total_units = 0
        self.total_credits = 0.0
        self.unique_texts = set()
        self.first_generated_at = None
        self.last_generated_at = None

    def record_cache_hit(self):
        with self._lock:
            self.cache_hits += 1
        return self.cache_hits

    def record_reuse(self):
        """记录复用了另一线程正在生成/刚生成的同一请求。"""
        with self._lock:
            self.reused_requests += 1
        return self.reused_requests

    def record_generation(self, text, source='', key='', duration=0.0, ts=None):
        units = billable_units(text)
        credits = units / 10.0
        now = float(ts if ts is not None else time.time())
        with self._lock:
            self.generated_count += 1
            self.total_units += units
            self.total_credits += credits
            self.unique_texts.add(str(text or ''))
            if self.first_generated_at is None:
                self.first_generated_at = now
            self.last_generated_at = now
        return {
            'units': units,
            'credits': credits,
            'source': source,
            'key': key,
            'duration': float(duration or 0.0),
        }

    def snapshot(self):
        now = time.time()
        with self._lock:
            elapsed = max(0.0, now - self.started_at)
            active_elapsed = (max(0.0, now - self.first_generated_at)
                              if self.first_generated_at is not None else 0.0)
            generated = self.generated_count
            unique = len(self.unique_texts)
            total_credits = self.total_credits
            return {
                'elapsed_seconds': elapsed,
                'active_seconds': active_elapsed,
                'generated_count': generated,
                'unique_count': unique,
                'cache_hits': self.cache_hits,
                'reused_requests': self.reused_requests,
                'total_units': self.total_units,
                'total_credits': total_credits,
                'avg_credits_per_generated': (
                    total_credits / generated if generated else 0.0),
                'avg_credits_per_unique': (
                    total_credits / unique if unique else 0.0),
                'credits_per_minute': (
                    total_credits / (active_elapsed / 60.0)
                    if active_elapsed >= 1.0 else 0.0),
            }


def format_snapshot(snapshot):
    return (
        '累计 %.2f 积分 | 新生成 %d 句 / 去重 %d 句 / 缓存命中 %d 句 / '
        '请求复用 %d 句 | '
        '生成均耗 %.2f/句 | 去重均耗 %.2f/句 | 活跃 %.2f 积分/分钟'
        % (
            snapshot.get('total_credits', 0.0),
            snapshot.get('generated_count', 0),
            snapshot.get('unique_count', 0),
            snapshot.get('cache_hits', 0),
            snapshot.get('reused_requests', 0),
            snapshot.get('avg_credits_per_generated', 0.0),
            snapshot.get('avg_credits_per_unique', 0.0),
            snapshot.get('credits_per_minute', 0.0),
        )
    )
