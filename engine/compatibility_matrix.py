# -*- coding: utf-8 -*-
"""Supported runtime combinations and compatibility lookup."""


MATRIX_VERSION = 1

RUNTIME_MATRIX = (
    {
        'id': 'bepinex5-bundled',
        'runtime_kind': 'bepinex5',
        'bepinex_version': '5.4.23.2',
        'lomassistant': 'optional',
        'plugin': 'LomVoiceSpy.dll',
        'support': 'supported',
        'summary': 'BepInEx 5 内置组件（简体/繁体）',
    },
    {
        'id': 'bepinex6-native',
        'runtime_kind': 'bepinex6',
        'bepinex_version': '6.x',
        'lomassistant': 'optional',
        'plugin': 'LomVoiceSpy.BepInEx6.dll',
        'support': 'supported',
        'summary': 'BepInEx 6 原生插件（简体/繁体）',
    },
    {
        'id': 'missing-bepinex',
        'runtime_kind': 'none',
        'bepinex_version': '',
        'lomassistant': 'not-applicable',
        'plugin': '',
        'support': 'needs-install',
        'summary': '未安装 BepInEx，需要安装内置运行组件',
    },
    {
        'id': 'unknown-bepinex',
        'runtime_kind': 'unknown',
        'bepinex_version': '',
        'lomassistant': 'unknown',
        'plugin': '',
        'support': 'manual-check',
        'summary': '运行组件状态不明确，需要检查或修复',
    },
)

CLIENT_SERVER_MATRIX = (
    {
        'id': 'session-plan',
        'client': '>=0.16.0',
        'server': 'session_plan v1',
        'mode': '服务端会话定位、预读与 Free/Character 学习',
        'support': 'recommended',
    },
    {
        'id': 'legacy-client-new-server',
        'client': '<0.16.0',
        'server': 'session_plan v1 + legacy endpoints',
        'mode': '旧客户端继续使用 plan/prefetch 接口',
        'support': 'supported',
    },
    {
        'id': 'new-client-legacy-server',
        'client': '>=0.16.0',
        'server': 'session_plan unavailable',
        'mode': '一次探测后回退本地定位和旧预读接口',
        'support': 'degraded',
    },
)


def rows():
    return {
        'version': MATRIX_VERSION,
        'runtime': [dict(row) for row in RUNTIME_MATRIX],
        'client_server': [dict(row) for row in CLIENT_SERVER_MATRIX],
    }


def runtime_match(state):
    state = state or {}
    kind = str(state.get('runtime_kind') or '').strip().lower()
    for row in RUNTIME_MATRIX:
        if row.get('runtime_kind') == kind:
            result = dict(row)
            result['lomassistant_detected'] = bool(
                state.get('lomassistant_detected'))
            result['plugin_supported'] = bool(
                state.get('plugin_supported'))
            return result
    return {
        'id': 'unchecked',
        'runtime_kind': kind or 'unchecked',
        'support': 'unknown',
        'summary': '尚未检查运行组件',
        'lomassistant_detected': bool(
            state.get('lomassistant_detected')),
        'plugin_supported': bool(state.get('plugin_supported')),
    }
