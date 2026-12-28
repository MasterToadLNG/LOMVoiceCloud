# -*- coding: utf-8 -*-
"""终端台词高亮。"""
import ctypes
import os
import sys


RESET = '\033[0m'
SPOKEN = '\033[1;33m'


def _enable_windows_ansi():
    if os.name != 'nt':
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(
            handle, mode.value | 0x0004))
    except Exception:
        return False


def supports_color(stream=None):
    stream = stream or sys.stdout
    if os.environ.get('NO_COLOR'):
        return False
    try:
        if not stream.isatty():
            return False
    except Exception:
        return False
    return _enable_windows_ansi()


def highlighted(text, enabled=True):
    text = str(text or '')
    if not enabled:
        return text
    return SPOKEN + text + RESET


def print_current_text(text, enabled=True, status='', tag=''):
    prefix = '  ▶ 当前台词：'
    if tag:
        prefix += str(tag)
    if status:
        prefix += '[%s] ' % status
    line = prefix + highlighted(text, enabled)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # Windows GBK consoles cannot encode the decorative arrow.
        print(line.replace('▶', '>>'), flush=True)
