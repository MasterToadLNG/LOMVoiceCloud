# -*- coding: utf-8 -*-
"""Windows DPAPI helpers for local secrets."""
import base64
import ctypes
import os


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ('cbData', ctypes.c_uint32),
        ('pbData', ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _blob(value):
    return _DataBlob(
        len(value),
        ctypes.cast(
            ctypes.create_string_buffer(value, len(value)),
            ctypes.POINTER(ctypes.c_ubyte)))


def _protect_windows(secret):
    raw = secret.encode('utf-8')
    in_blob = _blob(raw)
    out_blob = _DataBlob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(in_blob), None, None, None, None, 0,
        ctypes.byref(out_blob))
    if not ok:
        raise OSError('Windows DPAPI 加密失败')
    try:
        return base64.b64encode(
            ctypes.string_at(out_blob.pbData, out_blob.cbData)).decode('ascii')
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def _unprotect_windows(value):
    raw = base64.b64decode(value.encode('ascii'))
    in_blob = _blob(raw)
    out_blob = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0,
        ctypes.byref(out_blob))
    if not ok:
        raise OSError('Windows DPAPI 解密失败')
    try:
        return ctypes.string_at(
            out_blob.pbData, out_blob.cbData).decode('utf-8')
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def protect_secret(secret):
    secret = str(secret or '').strip()
    if os.name == 'nt':
        return 'dpapi:' + _protect_windows(secret)
    return 'plain:' + base64.b64encode(secret.encode('utf-8')).decode('ascii')


def unprotect_secret(value):
    value = str(value or '')
    if value.startswith('dpapi:') and os.name == 'nt':
        return _unprotect_windows(value[6:])
    if value.startswith('plain:'):
        return base64.b64decode(value[6:]).decode('utf-8')
    return ''
