# -*- coding: utf-8 -*-
"""Thread-safe prefetch lifecycle counters for session diagnostics."""
import threading


class PrefetchMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.planned = 0
        self.confirmed = 0
        self.predicted = 0
        self.deferred = 0
        self.current_skipped = 0
        self.canceled_before_submit = 0
        self.canceled_after_submit = 0
        self.canceled_after_submit_units = 0
        self.canceled_after_submit_credits = 0.0
        self.completed = 0
        self.failed = 0
        self.miss_reasons = {}
        self.selection_events = 0
        self.selection_planned = 0
        self.selection_estimated_credits = 0.0
        self.selection_completed = 0
        self.selection_actual_credits = 0.0
        self.selection_canceled = 0
        self.selection_canceled_credits = 0.0
        self.selection_failed = 0
        self.selection_skipped = {}

    def record_planned(self, confirmed=False):
        with self._lock:
            self.planned += 1
            if confirmed:
                self.confirmed += 1
            else:
                self.predicted += 1

    def record_deferred(self):
        with self._lock:
            self.deferred += 1

    def record_current_skipped(self):
        with self._lock:
            self.current_skipped += 1

    def record_cancel(self, after_submit=False, text='', units=0, credits=0.0):
        with self._lock:
            if after_submit:
                self.canceled_after_submit += 1
                self.canceled_after_submit_units += int(units or 0)
                self.canceled_after_submit_credits += float(credits or 0.0)
            else:
                self.canceled_before_submit += 1

    def record_completed(self):
        with self._lock:
            self.completed += 1

    def record_failed(self):
        with self._lock:
            self.failed += 1

    def record_miss(self, reason=''):
        reason = str(reason or 'unknown')
        with self._lock:
            self.miss_reasons[reason] = self.miss_reasons.get(reason, 0) + 1

    def record_selection_event(self):
        with self._lock:
            self.selection_events += 1

    def record_selection_planned(self, credits=0.0):
        with self._lock:
            self.selection_planned += 1
            self.selection_estimated_credits += max(
                0.0, float(credits or 0.0))

    def record_selection_completed(self, credits=0.0):
        with self._lock:
            self.selection_completed += 1
            self.selection_actual_credits += max(
                0.0, float(credits or 0.0))

    def record_selection_canceled(self, credits=0.0):
        with self._lock:
            self.selection_canceled += 1
            self.selection_canceled_credits += max(
                0.0, float(credits or 0.0))

    def record_selection_failed(self):
        with self._lock:
            self.selection_failed += 1

    def record_selection_skipped(self, reason=''):
        reason = str(reason or 'unknown')
        with self._lock:
            self.selection_skipped[reason] = (
                self.selection_skipped.get(reason, 0) + 1)

    def snapshot(self):
        with self._lock:
            return {
                'planned': self.planned,
                'confirmed': self.confirmed,
                'predicted': self.predicted,
                'deferred': self.deferred,
                'current_skipped': self.current_skipped,
                'canceled_before_submit': self.canceled_before_submit,
                'canceled_after_submit': self.canceled_after_submit,
                'canceled_after_submit_units': (
                    self.canceled_after_submit_units),
                'canceled_after_submit_credits': (
                    self.canceled_after_submit_credits),
                'completed': self.completed,
                'failed': self.failed,
                'miss_reasons': dict(self.miss_reasons),
                'selection': {
                    'events': self.selection_events,
                    'planned': self.selection_planned,
                    'estimated_credits': self.selection_estimated_credits,
                    'completed': self.selection_completed,
                    'actual_credits': self.selection_actual_credits,
                    'canceled': self.selection_canceled,
                    'canceled_credits': self.selection_canceled_credits,
                    'failed': self.selection_failed,
                    'skipped': dict(self.selection_skipped),
                },
            }

    def format(self):
        data = self.snapshot()
        reasons = ', '.join(
            '%s=%d' % item for item in sorted(data['miss_reasons'].items()))
        selection = data['selection']
        selection_skipped = ', '.join(
            '%s=%d' % item
            for item in sorted(selection['skipped'].items()))
        return (
            '计划 %d（确认 %d / 预测 %d） | 待确认 %d | 当前句跳过 %d | '
            '取消 %d（提交前 %d / 提交后 %d） | 完成 %d | 失败 %d | '
            '预计浪费 %.2f 积分 | 选支 %d/计划%d/完成%d/实际%.2f积分'
            '/取消%d/失败%d/跳过[%s] | 未命中原因 [%s]'
            % (
                data['planned'], data['confirmed'], data['predicted'],
                data['deferred'], data['current_skipped'],
                data['canceled_before_submit'] + data['canceled_after_submit'],
                data['canceled_before_submit'],
                data['canceled_after_submit'], data['completed'],
                data['failed'], data['canceled_after_submit_credits'],
                selection['events'], selection['planned'],
                selection['completed'], selection['actual_credits'],
                selection['canceled'], selection['failed'],
                selection_skipped or '-', reasons or '-'
            )
        )
