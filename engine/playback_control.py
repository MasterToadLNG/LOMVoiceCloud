# -*- coding: utf-8 -*-
"""UI <-> live_tts structured control events and command parsing.

When ``HUOXIA_UI_CONTROL=1``, the UI launches live_tts with stdin/stderr
dedicated to compact JSON-lines control messages. Normal command-line
launches leave the flag unset and keep their existing console behaviour.
"""
import json
import os
import sys
import threading
import time

import line_feedback


UI_CONTROL_ENV = 'HUOXIA_UI_CONTROL'
COMMAND_ACTIONS = frozenset(('regenerate_current', 'report_problem'))
MAX_COMMAND_ID = 80
AUTO_ADVANCE_FILENAME = 'auto_advance.json'
_emit_lock = threading.Lock()


def control_enabled(environ=None):
    values = os.environ if environ is None else environ
    return str(values.get(UI_CONTROL_ENV) or '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def emit_event(event_type, enabled=None, stream=None, **fields):
    """Write one machine-readable event to stderr in UI control mode."""
    if enabled is None:
        enabled = control_enabled()
    if not enabled:
        return False
    payload = {'type': str(event_type or '')}
    payload.update(fields)
    line = json.dumps(
        payload, ensure_ascii=True, separators=(',', ':'))
    target = sys.stderr if stream is None else stream
    with _emit_lock:
        target.write(line + '\n')
        target.flush()
    return True


def parse_event(line):
    """Parse a JSON-lines control event; malformed or unrelated output is None."""
    try:
        payload = json.loads(str(line or '').strip())
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if not str(payload.get('type') or '').strip():
        return None
    return payload


def parse_command(line):
    """Validate one UI -> live_tts command."""
    try:
        payload = json.loads(str(line or '').strip())
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    action = str(payload.get('action') or '').strip()
    if action not in COMMAND_ACTIONS:
        return None
    command_id = str(payload.get('id') or '').strip()[:MAX_COMMAND_ID]
    if not command_id:
        return None
    result = {
        'action': action,
        'id': command_id,
    }
    try:
        snapshot_id = int(payload.get('snapshot_id') or 0)
    except (TypeError, ValueError):
        snapshot_id = 0
    if snapshot_id < 0:
        snapshot_id = 0
    result['snapshot_id'] = snapshot_id
    if action == 'report_problem':
        reason = line_feedback.normalize_reason(payload.get('reason'))
        if not reason:
            return None
        result['reason'] = reason
        result['note'] = line_feedback.normalize_note(
            payload.get('note'), max_len=200)
    return result


def public_line_event(snapshot):
    """Return the small, UI-facing subset of a current-line snapshot."""
    snapshot = snapshot or {}
    return {
        'id': int(snapshot.get('id') or 0),
        'text': str(snapshot.get('text') or ''),
        'provider': str(snapshot.get('provider') or ''),
        'voice_name': str(snapshot.get('voice_name') or ''),
        'voice_slot': str(snapshot.get('voice_slot') or ''),
        'source': str(snapshot.get('source') or ''),
        'take_revision': int(snapshot.get('take_revision') or 0),
        'estimated_credits': float(
            snapshot.get('estimated_credits') or 0.0),
        'content_scope': str(
            snapshot.get('content_scope') or 'official'),
        'can_regenerate_personal': bool(
            snapshot.get('can_regenerate_personal')),
    }


def build_problem_report_payload(snapshot, reason, note=''):
    """Build the server feedback payload without keys, tokens, or raw audio."""
    snapshot = snapshot or {}
    normalized_reason = line_feedback.normalize_reason(reason)
    if not normalized_reason:
        raise ValueError('不支持的问题类型')
    return {
        'text': str(snapshot.get('text') or '')[:2000],
        'speech_text': str(snapshot.get('speech_text') or '')[:2000],
        'oid': str(snapshot.get('oid') or '')[:120],
        'art_id': str(snapshot.get('art_id') or '')[:120],
        'face': str(snapshot.get('face') or '')[:120],
        'provider': str(snapshot.get('provider') or '')[:24],
        'voice_slot': str(snapshot.get('voice_slot') or '')[:120],
        'cache_key': str(snapshot.get('cache_key') or '')[:128],
        'take_revision': max(0, int(snapshot.get('take_revision') or 0)),
        'generation_tag': str(snapshot.get('generation_tag') or '')[:64],
        'instruction': str(snapshot.get('instruction') or '')[:1000],
        'style': str(snapshot.get('style') or '')[:200],
        'chunk_count': max(0, int(snapshot.get('chunk_count') or 0)),
        'source': str(snapshot.get('source') or '')[:40],
        'reason': normalized_reason,
        'note': line_feedback.normalize_note(note, max_len=200),
    }


def build_auto_advance_request(dialog_at, snapshot_id=0, now=None):
    """Build the text-free plugin request written after playback finishes."""
    try:
        dialog_time = int(dialog_at)
        snapshot = max(0, int(snapshot_id or 0))
    except (TypeError, ValueError):
        raise ValueError('无效的自动播放台词标识')
    if dialog_time <= 0:
        raise ValueError('无效的自动播放台词时间')
    created_at = int(round(
        (time.time() if now is None else float(now)) * 1000.0))
    return {
        'dialog_at': dialog_time,
        'created_at': created_at,
        'snapshot_id': snapshot,
    }


def write_auto_advance_request(data_dir, dialog_at, snapshot_id=0,
                               now=None):
    """Atomically publish one one-shot auto-advance request for the plugin."""
    payload = build_auto_advance_request(
        dialog_at, snapshot_id=snapshot_id, now=now)
    directory = os.fspath(data_dir)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, AUTO_ADVANCE_FILENAME)
    temporary = path + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=True,
                  separators=(',', ':'))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return path
