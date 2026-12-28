# -*- coding: utf-8 -*-
"""Pure formatting and command helpers for the desktop UI."""
from datetime import datetime
import json
import time

import user_credit_meter


def format_invite_validity(expires_at, now=None, label='邀请码'):
    try:
        expires_at = int(expires_at or 0)
    except (TypeError, ValueError):
        expires_at = 0
    if not expires_at:
        return '%s有效期：永久' % label
    current = time.time() if now is None else float(now)
    remaining = max(0, expires_at - current)
    if remaining >= 86400:
        remaining_text = '剩余%d天%d小时' % (
            int(remaining // 86400), int((remaining % 86400) // 3600))
    elif remaining >= 3600:
        remaining_text = '剩余%d小时%d分' % (
            int(remaining // 3600), int((remaining % 3600) // 60))
    elif remaining >= 60:
        remaining_text = '剩余%d分' % int(remaining // 60)
    else:
        remaining_text = '剩余不足1分钟'
    expire_text = datetime.fromtimestamp(expires_at).strftime(
        '%Y-%m-%d %H:%M')
    return '%s有效期：至 %s（%s）' % (
        label, expire_text, remaining_text)


def format_user_credit_status(status):
    status = status or {}
    if not status:
        return '个人音色积分：未启用'
    prefix = (
        '个人音色积分（上次会话）：'
        if status.get('finished') else '个人音色积分：')
    return prefix + user_credit_meter.format_snapshot(status)


def version_tuple(value):
    parts = []
    for part in str(value or '').replace('-', '.').split('.'):
        digits = ''.join(char for char in part if char.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


USER_LOG_MARKERS = (
    '▶ 当前台词：',
    '[已启动]',
    '[预读生成]',
    '[重新生成]',
    '[问题标记]',
)


USER_LOG_ERROR_MARKERS = (
    '[未匹配]',
    '[启动失败]',
    '[预读入库失败]',
    '[缓存播放失败]',
    '[音色重试失败]',
    '[警告]',
    '失败',
    '错误',
    '异常',
    '未加载插件',
    '[UI] 配音进程已退出',
    'Traceback (most recent call last)',
)


def user_visible_log(text):
    """Return concise user-facing runtime output, or ``None`` to hide it."""
    value = str(text or '').rstrip()
    stripped = value.lstrip()
    if not stripped:
        return None
    for marker in USER_LOG_MARKERS:
        position = stripped.find(marker)
        if position >= 0:
            return stripped[position:]
    if any(marker in stripped for marker in USER_LOG_ERROR_MARKERS):
        return stripped
    return None


def connection_status_text(provider, slot_count, has_invite=True):
    """User-facing connection state without internal manifest diagnostics."""
    access = '邀请码有效' if has_invite else '公开账号'
    return '已连接 | %s | provider=%s | 云端槽位=%d' % (
        access, str(provider or ''), int(slot_count or 0))


def mod_credit_text(usage):
    """Return the MOD-credit label when the usage payload contains a balance."""
    usage = usage or {}
    if usage.get('mod_credits_balance') is None:
        return None
    return 'MOD 积分：%.2f' % float(usage.get('mod_credits_balance') or 0.0)


def build_voice_command(python_executable, live_tts_path, output_device):
    command = [
        str(python_executable), '-u', str(live_tts_path),
        '--no-color',
        '--output-device', str(output_device or ''),
        '--prefetch-branches', '1',
        '--prefetch-branch-lines', '1',
        '--prefetch-branch-tail-lines', '4',
        '--prefetch-branch-budget', '30',
    ]
    return command


def build_control_command(action, command_id, snapshot_id=0,
                          reason='', note=''):
    """Build a compact JSON command for the live_tts control channel."""
    payload = {
        'id': str(command_id or ''),
        'action': str(action or ''),
        'snapshot_id': int(snapshot_id or 0),
    }
    if action == 'report_problem':
        payload['reason'] = str(reason or '')
        payload['note'] = str(note or '')
    return json.dumps(
        payload, ensure_ascii=True, separators=(',', ':'))


def current_line_action_text(event, running=True, regenerating=False,
                             reporting=False):
    """Describe the available actions for the current realtime line."""
    if not running:
        return '当前台词：等待配音进程'
    if regenerating:
        return '当前台词：正在重新生成个人音色...'
    if reporting:
        return '当前台词：正在提交问题标记...'
    event = event or {}
    if not event.get('id'):
        return '当前台词：等待台词播放'
    if event.get('can_regenerate_personal'):
        return '当前台词：个人音色，可本地重新生成'
    return '当前台词：云端声线，仅维护者可重新生成'


def empty_cache_counts():
    return {
        'local_cache': 0,
        'gateway_cache': 0,
        'cloud_generated': 0,
        'personal': 0,
    }


def cache_source_key(source):
    return {
        'local-cache': 'local_cache',
        'user-cache': 'personal',
        'gateway-cache': 'gateway_cache',
        'cloud': 'cloud_generated',
        'user-voice': 'personal',
    }.get(str(source or ''), '')


def update_cache_counts(counts, source):
    result = dict(empty_cache_counts())
    result.update(counts or {})
    key = cache_source_key(source)
    if key:
        result[key] = int(result.get(key) or 0) + 1
    return result


def cache_status_text(source, counts=None):
    labels = {
        'local-cache': '本地缓存',
        'user-cache': '个人音色本地缓存',
        'gateway-cache': '云端共享缓存',
        'cloud': '云端新生成',
        'user-voice': '个人音色新生成',
    }
    counts = counts or empty_cache_counts()
    current = labels.get(str(source or ''), '等待配音')
    return (
        '缓存状态：%s｜本会话：本地 %d · 云端共享 %d · 云端新生成 %d · '
        '个人音色 %d'
        % (
            current,
            int(counts.get('local_cache') or 0),
            int(counts.get('gateway_cache') or 0),
            int(counts.get('cloud_generated') or 0),
            int(counts.get('personal') or 0),
        )
    )


def format_playback_speed(speed):
    value = round(float(speed or 1.0), 2)
    return '整体播放语速：%.2fx（下一句生效）' % value


def format_friend_invite_result(payload):
    """Return the one-time friend code and its redemption summary."""
    payload = payload or {}
    code = str(payload.get('code') or '').strip()
    if not code:
        raise ValueError('服务端未返回好友邀请码')
    access_hours = max(0, int(payload.get('access_hours') or 0))
    if access_hours and access_hours % 24 == 0:
        period = '%d 天' % (access_hours // 24)
    else:
        period = '%d 小时' % access_hours
    credits = float(payload.get('mod_credits_grant') or 0.0)
    expires_at = int(payload.get('expires_at') or 0)
    expiry = (
        '需在 %s 前兑换' % datetime.fromtimestamp(expires_at).strftime(
            '%Y-%m-%d %H:%M')
        if expires_at else '领取后请尽快兑换')
    return (
        '好友邀请码：%s\n'
        '好友兑换后获得轻量支持版 %s和 %g MOD 积分。\n'
        '%s；兑换后访问期从兑换时开始计算。\n'
        '邀请码仅显示一次，请妥善保存。'
        % (code, period, credits, expiry)
    )
