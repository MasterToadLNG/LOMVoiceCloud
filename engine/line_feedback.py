# -*- coding: utf-8 -*-
"""Shared problem-report categories and input normalization."""
import re
import unicodedata


REASON_OPTIONS = (
    ('segmentation', '断句或停顿异常'),
    ('pronunciation', '读音错误'),
    ('truncated', '漏读、重复或截断'),
    ('voice_drift', '语速或音调漂移'),
    ('emotion', '情绪或语气不符'),
    ('wrong_voice', '声线不像当前角色'),
    ('noise', '爆音、杂音或音效异常'),
    ('other', '其他问题'),
)
REASON_LABELS = {reason_id: label for reason_id, label in REASON_OPTIONS}
REASON_IDS = frozenset(REASON_LABELS)
DEFAULT_REASON = 'segmentation'


def normalize_reason(value):
    """Return a stable reason id, or an empty string when unsupported."""
    raw = str(value or '').strip()
    if raw in REASON_IDS:
        return raw
    for reason_id, label in REASON_OPTIONS:
        if raw == label:
            return reason_id
    return ''


def normalize_note(value, max_len=200):
    """Keep a short printable note without control characters or HTML."""
    if value is None:
        return ''
    text = unicodedata.normalize('NFKC', str(value))
    text = ''.join(
        char for char in text
        if char in (' ', '\t', '\n') or ord(char) >= 32
    )
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\s*\n+\s*', ' ', text)
    text = text.replace('<', '‹').replace('>', '›')
    return text.strip()[:max(0, int(max_len))]
