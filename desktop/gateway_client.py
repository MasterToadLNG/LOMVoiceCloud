# -*- coding: utf-8 -*-
"""Minimal authenticated gateway client used by the desktop UI."""
import requests


class InviteCodeError(RuntimeError):
    pass


class FriendInviteError(RuntimeError):
    pass


class UsageTokenError(RuntimeError):
    pass


def exchange_access(base, invite_code, client_id, verify=True):
    """Exchange public access or an invite code for a fresh access token."""
    token_resp = requests.post(
        base.rstrip('/') + '/test/auth/exchange',
        json={
            'invite_code': invite_code,
            'user_name': client_id,
            'client_id': client_id,
        },
        timeout=10, verify=verify)
    if token_resp.status_code in (401, 403):
        detail = ''
        try:
            detail = token_resp.json().get('detail') or ''
        except Exception:
            pass
        raise InviteCodeError(detail or '服务端拒绝兑换测试 token')
    token_resp.raise_for_status()
    payload = token_resp.json()
    if not isinstance(payload, dict) or not payload.get('access_token'):
        raise InviteCodeError('服务端没有返回 access_token')
    return payload


def verify_connection(base, invite_code, client_id, verify=True):
    health = requests.get(base + '/health', timeout=8, verify=verify)
    health.raise_for_status()
    service = health.json()
    token_payload = exchange_access(
        base, invite_code, client_id, verify=verify)
    headers = {
        'Authorization': 'Bearer ' + token_payload['access_token']}
    detailed_health = requests.get(
        base + '/test/health', headers=headers,
        timeout=10, verify=verify)
    detailed_health.raise_for_status()
    service.update(detailed_health.json())
    manifest = requests.get(
        base + '/test/manifest', headers=headers,
        timeout=30, verify=verify)
    manifest.raise_for_status()
    usage = requests.get(
        base + '/test/usage', headers=headers,
        timeout=10, verify=verify)
    usage.raise_for_status()
    return service, token_payload, manifest.json(), usage.json()


def fetch_usage(base, access_token, verify=True):
    """Read the current account usage with an existing access token."""
    response = requests.get(
        base.rstrip('/') + '/test/usage',
        headers={'Authorization': 'Bearer ' + str(access_token or '')},
        timeout=10, verify=verify)
    if response.status_code in (401, 403):
        raise UsageTokenError('网关访问令牌已失效')
    response.raise_for_status()
    return response.json()


def issue_friend_invite(base, access_token, verify=True):
    """Claim one unused supporter friend code for the current account."""
    response = requests.post(
        base.rstrip('/') + '/test/friend-invites/issue',
        headers={'Authorization': 'Bearer ' + str(access_token or '')},
        timeout=15, verify=verify)
    if response.status_code == 404:
        detail = ''
        try:
            detail = response.json().get('detail') or ''
        except Exception:
            pass
        raise FriendInviteError(detail or '暂无可用好友邀请码')
    response.raise_for_status()
    return response.json()
