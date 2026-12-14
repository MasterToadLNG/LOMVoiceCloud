# -*- coding: utf-8 -*-
"""Rotating text logs, structured events and crash records."""
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import threading
import traceback

import runtime_paths


_CONFIGURED = set()
_LOCK = threading.Lock()


def log_dir():
    path = runtime_paths.user_data_dir() / 'logs'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _logger_name(name):
    return 'huoxia.' + str(name or 'app').replace('.', '_')


def setup(name, max_bytes=2 * 1024 * 1024, backups=3):
    key = str(name or 'app')
    with _LOCK:
        logger = logging.getLogger(_logger_name(key))
        if key in _CONFIGURED:
            return logger
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler = RotatingFileHandler(
            str(log_dir() / (key + '.log')),
            maxBytes=max(64 * 1024, int(max_bytes)),
            backupCount=max(1, int(backups)),
            encoding='utf-8')
        handler.setFormatter(logging.Formatter(
            '%(asctime)s %(levelname)s %(threadName)s %(message)s'))
        logger.addHandler(handler)
        _CONFIGURED.add(key)
        return logger


def write_line(name, line, level=logging.INFO):
    logger = setup(name)
    text = str(line or '').rstrip()
    if text:
        logger.log(level, text)


def event(name, event_name, level=logging.INFO, **fields):
    logger = setup(name)
    payload = {
        'ts': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
        'event': str(event_name),
    }
    payload.update(fields or {})
    logger.log(
        level,
        'EVENT ' + json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')))


def close(name):
    key = str(name or 'app')
    with _LOCK:
        logger = logging.getLogger(_logger_name(key))
        for handler in list(logger.handlers):
            try:
                handler.close()
            finally:
                logger.removeHandler(handler)
        _CONFIGURED.discard(key)


def crash_path():
    return log_dir() / 'crash.log'


def record_exception(source, exc_type, exc_value, exc_tb):
    text = ''.join(traceback.format_exception(
        exc_type, exc_value, exc_tb))
    with _LOCK:
        with crash_path().open('a', encoding='utf-8') as handle:
            handle.write(
                '\n[%s] %s pid=%s\n'
                % (datetime.now(timezone.utc).isoformat(
                    timespec='seconds'), source, os.getpid()))
            handle.write(text)
            if not text.endswith('\n'):
                handle.write('\n')


def install_exception_hooks(name):
    setup(name)

    def sys_hook(exc_type, exc_value, exc_tb):
        record_exception('%s.main' % name, exc_type, exc_value, exc_tb)
        traceback.print_exception(exc_type, exc_value, exc_tb)

    def thread_hook(args):
        record_exception(
            '%s.thread:%s' % (
                name, getattr(args.thread, 'name', 'unknown')),
            args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = sys_hook
    threading.excepthook = thread_hook
