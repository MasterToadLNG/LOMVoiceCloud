# -*- coding: utf-8 -*-
"""统计用户个人 Breeze 音色在本次配音会话中的积分消耗。

本地按 Breeze 公开计费规则估算每句消耗；余额来自用户自己的
``account.balance()``，只作为账户级权威参考。余额可能仍在结算中，
因此不能把余额变化直接冒充为最终账单。
"""
import json
import os
from pathlib import Path
import threading
import time

import credit_meter
import runtime_paths


STATUS_FILE = runtime_paths.runtime_file('user_credit_status.json')


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def balance_credits(payload):
    """Return Breeze balance in credits from an account.balance response."""
    if not isinstance(payload, dict):
        return None
    millicredits = _number(payload.get('balance_millicredits'))
    if millicredits is not None:
        return millicredits / 1000.0
    return _number(payload.get('balance'))


class UserCreditMeter:
    """Thread-safe local estimate plus Breeze balance snapshots."""

    def __init__(self, started_at=None):
        self.started_at = float(
            started_at if started_at is not None else time.time())
        self._lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._closed = False
        self.generated_count = 0
        self.cache_hits = 0
        self.total_units = 0
        self.estimated_credits = 0.0
        self.first_generated_at = None
        self.last_generated_at = None
        self.balance_start = None
        self.balance_current = None
        self.balance_checked_at = 0.0
        self.balance_pending = False
        self.balance_error = ''

    def update_balance(self, payload, ts=None):
        value = balance_credits(payload)
        if value is None:
            raise ValueError('Breeze 余额响应缺少 balance')
        now = float(ts if ts is not None else time.time())
        with self._lock:
            if self.balance_start is None:
                self.balance_start = value
            self.balance_current = value
            self.balance_checked_at = now
            self.balance_pending = bool(
                (payload or {}).get('settlement_pending'))
            self.balance_error = ''
        return value

    def record_balance_error(self, error, ts=None):
        now = float(ts if ts is not None else time.time())
        with self._lock:
            self.balance_checked_at = now
            self.balance_error = str(error or '')[:160]

    def record_generation(self, text, source='', key='', duration=0.0,
                          ts=None):
        units = credit_meter.billable_units(text)
        credits = units / 10.0
        now = float(ts if ts is not None else time.time())
        with self._lock:
            self.generated_count += 1
            self.total_units += units
            self.estimated_credits += credits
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

    def record_cache_hit(self):
        with self._lock:
            self.cache_hits += 1
        return self.cache_hits

    def snapshot(self):
        now = time.time()
        with self._lock:
            balance_delta = None
            if (self.balance_start is not None
                    and self.balance_current is not None):
                balance_delta = max(
                    0.0, self.balance_start - self.balance_current)
            active_elapsed = (
                max(0.0, now - self.first_generated_at)
                if self.first_generated_at is not None else 0.0)
            generated = self.generated_count
            return {
                'started_at': self.started_at,
                'updated_at': now,
                'generated_count': generated,
                'cache_hits': self.cache_hits,
                'total_units': self.total_units,
                'estimated_credits': self.estimated_credits,
                'estimated_avg_credits_per_generated': (
                    self.estimated_credits / generated if generated else 0.0),
                'estimated_credits_per_minute': (
                    self.estimated_credits / (active_elapsed / 60.0)
                    if active_elapsed >= 1.0 else 0.0),
                'balance_start': self.balance_start,
                'balance_current': self.balance_current,
                'balance_delta': balance_delta,
                'balance_pending': self.balance_pending,
                'balance_checked_at': self.balance_checked_at,
                'balance_error': self.balance_error,
            }

    def write_status(self, path=None, active=True, finished=False):
        payload = self.snapshot()
        payload.update({
            'version': 1,
            'active': bool(active),
            'finished': bool(finished),
        })
        with self._status_lock:
            if self._closed and not finished:
                return payload
            if finished:
                self._closed = True
            save_status(payload, path=path)
        return payload


def format_snapshot(snapshot):
    snapshot = snapshot or {}
    parts = [
        '本次生成 %d 句，估算 %.2f 积分'
        % (snapshot.get('generated_count', 0),
           snapshot.get('estimated_credits', 0.0))
    ]
    balance = _number(snapshot.get('balance_current'))
    if balance is not None:
        parts.append('Breeze 余额 %.2f' % balance)
        delta = _number(snapshot.get('balance_delta'))
        if delta is not None:
            suffix = '（待结算）' if snapshot.get('balance_pending') else ''
            parts.append('余额减少 %.2f%s' % (delta, suffix))
    elif snapshot.get('balance_error'):
        parts.append('Breeze 余额暂不可用')
    if snapshot.get('cache_hits'):
        parts.append('个人音色缓存命中 %d 句' % snapshot['cache_hits'])
    return '；'.join(parts)


def save_status(payload, path=None):
    path = Path(path or STATUS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(
        json.dumps(payload or {}, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')
    os.replace(str(tmp), str(path))


def load_status(path=None):
    path = Path(path or STATUS_FILE)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def clear_status(path=None):
    path = Path(path or STATUS_FILE)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass
