# -*- coding: utf-8 -*-
"""Tail the plugin's local branch event log without uploading raw text."""
import json
from pathlib import Path


SELECTION_KINDS = frozenset(('menu_selected', 'dice_confirm'))


def relevant_event(row):
    """Normalize a local plugin event into the privacy-minimal wire event."""
    if not isinstance(row, dict):
        return None
    kind = str(row.get('kind') or '').strip()
    if kind not in SELECTION_KINDS:
        return None
    key = str(row.get('key') or '').strip()
    if not key.startswith('O_'):
        return None
    if kind == 'menu_selected' and row.get('mapped') is False:
        return None
    try:
        timestamp = int(row.get('t') or 0)
    except (TypeError, ValueError):
        timestamp = 0
    return {
        't': timestamp,
        'kind': kind,
        'key': key,
        'scene': str(row.get('scene') or ''),
    }


class BranchEventWatcher:
    """Incrementally read complete JSONL events appended by LomVoiceSpy."""

    def __init__(self, path, start_at_end=True):
        self.path = Path(path)
        self._offset = 0
        self._buffer = b''
        self._tail = b''
        try:
            if start_at_end and self.path.is_file():
                self._offset = self.path.stat().st_size
                with self.path.open('rb') as handle:
                    start = max(0, self._offset - 64)
                    handle.seek(start)
                    self._tail = handle.read(self._offset - start)
        except OSError:
            self._offset = 0
            self._tail = b''

    def poll(self):
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        reset = size < self._offset
        if not reset and self._offset > 0 and self._tail:
            try:
                with self.path.open('rb') as handle:
                    handle.seek(max(0, self._offset - len(self._tail)))
                    reset = handle.read(len(self._tail)) != self._tail
            except OSError:
                reset = True
        if reset:
            self._offset = 0
            self._buffer = b''
            self._tail = b''
        if size == self._offset:
            return []
        try:
            with self.path.open('rb') as handle:
                handle.seek(self._offset)
                chunk = handle.read()
        except OSError:
            return []
        self._offset += len(chunk)
        self._buffer += chunk
        self._tail = (self._tail + chunk)[-64:]
        parts = self._buffer.split(b'\n')
        self._buffer = parts.pop() if parts else b''
        result = []
        for raw in parts:
            if not raw.strip():
                continue
            try:
                row = json.loads(raw.decode('utf-8-sig', errors='replace'))
            except Exception:
                continue
            event = relevant_event(row)
            if event:
                result.append(event)
        return result
