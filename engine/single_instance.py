# -*- coding: utf-8 -*-
"""Windows 命名互斥锁，防止重复启动 live_tts 进程。"""
import ctypes
import os


_ERROR_ALREADY_EXISTS = 183
_held = {}


def acquire(name='HuoxiaPeiyin.LiveTTS'):
    """获取命名互斥锁；已存在时返回 None。"""
    if os.name != 'nt':
        return object()
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, str(name))
    if not handle:
        return None
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    _held[str(name)] = handle
    return handle


def release(handle=None, name='HuoxiaPeiyin.LiveTTS'):
    if os.name != 'nt':
        return
    kernel32 = ctypes.windll.kernel32
    key = str(name)
    target = handle or _held.get(key)
    if target:
        kernel32.CloseHandle(target)
        _held.pop(key, None)
