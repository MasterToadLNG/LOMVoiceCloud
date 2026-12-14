# -*- coding: utf-8 -*-
"""In-memory server manifest data for thin-client runtime use."""
import threading


_lock = threading.Lock()
_manifest = {}


def set_manifest(payload):
    global _manifest
    with _lock:
        _manifest = dict(payload or {})


def get(name, default=None):
    with _lock:
        value = _manifest.get(name)
    return default if value is None else value


def manifest():
    with _lock:
        return dict(_manifest)
