# -*- coding: utf-8 -*-
"""预读队列优先级与自适应窗口规则。"""

import re


PREFETCH_TARGET_SECONDS = 20.0
PREFETCH_MAX_LINES = 6


def estimate_duration(text):
    """粗略估算播放秒数，用于按时间而不是固定句数决定预读范围。"""
    value = str(text or '')
    cjk = sum(1 for char in value if '\u3400' <= char <= '\u9fff')
    other = sum(1 for char in value
                if not char.isspace() and not ('\u3400' <= char <= '\u9fff'))
    pauses = len(re.findall(r'[。！？!?；;，,]', value))
    return max(0.8, cjk * 0.28 + other * 0.07 + pauses * 0.35)


def window_indices(seqs, current_idx, min_lines=3, max_lines=6,
                   target_seconds=20.0):
    """返回当前句之后的自适应预读句号列表。"""
    min_lines = max(0, int(min_lines))
    max_lines = max(min_lines, int(max_lines))
    rows = list(seqs or [])
    future = [(int(j), text) for j, _speaker, text in rows
              if int(j) > int(current_idx)]
    total_seconds = 0.0
    for j, _speaker, text in rows:
        if int(j) == int(current_idx):
            total_seconds += estimate_duration(text)
            break
    selected = []
    for index, text in future[:max_lines]:
        selected.append(index)
        total_seconds += estimate_duration(text)
        if len(selected) >= min_lines and total_seconds >= target_seconds:
            break
    if len(selected) < min_lines:
        for index, _text in future:
            if index not in selected:
                selected.append(index)
            if len(selected) >= min_lines:
                break
    return selected[:max_lines]


def key_in_window(script, line_idx, window):
    """窗口统一使用 (script, line_idx) 键。"""
    return (str(script or ''), int(line_idx)) in set(window or set())


def queue_priority(script, line_idx, current_script, current_idx):
    """当前剧本按句号由近到远；战斗和其他剧本排在当前剧本之后。"""
    if script == current_script and isinstance(line_idx, int):
        return (0, line_idx)
    if script == '__battle__':
        return (1, max(0, int(current_idx) + 1))
    return (2, line_idx if isinstance(line_idx, int) else 0)


def in_window(script, line_idx, current_script, current_idx, depth):
    """当前剧本只允许预读当前句之后 depth 句。"""
    if script != current_script or not isinstance(line_idx, int):
        return True
    return int(current_idx) < line_idx <= int(current_idx) + max(0, int(depth))
