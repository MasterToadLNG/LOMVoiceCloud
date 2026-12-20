# -*- coding: utf-8 -*-
"""Optional user-owned Breeze voices and secure local credential storage."""
import hashlib
import json
import os
from pathlib import Path
import re
import time
import unicodedata

import runtime_paths
import secret_store
try:
    import text_normalizer
except Exception:
    text_normalizer = None


CREDENTIALS_FILE = runtime_paths.runtime_file('user_voice_credentials.json')
STATE_FILE = runtime_paths.runtime_file('user_voice_state.json')


class UserVoiceAuthError(ValueError):
    """User-facing Breeze authentication or ownership failure."""


def normalize_api_key(api_key):
    value = str(api_key or '').strip()
    def strip_quotes(text):
        while (len(text) >= 2 and text[0] == text[-1]
               and text[0] in "'\"`"):
            text = text[1:-1].strip()
        return text

    value = strip_quotes(value)
    lowered = value.lower()
    for prefix in ('authorization:', 'xi-api-key:'):
        if lowered.startswith(prefix):
            value = value[len(prefix):].strip()
            value = strip_quotes(value)
            lowered = value.lower()
    if lowered.startswith('bearer '):
        value = value[7:].strip()
        value = strip_quotes(value)
    return re.sub(r'\s+', '', value)


def validate_api_key(api_key):
    value = normalize_api_key(api_key)
    if not value:
        raise ValueError('Breeze 开发者 API Key 不能为空')
    if not value.startswith('brz_') or len(value) < 16:
        raise ValueError(
            'Breeze API Key 格式不正确。请填写开发者 API Key'
            '（以 brz_ 开头），不要填写邀请码、登录密码或账号 Token。')
    return value


def protect_secret(secret):
    return secret_store.protect_secret(secret)


def unprotect_secret(value):
    return secret_store.unprotect_secret(value)


def save_api_key(api_key):
    raw = str(api_key or '').strip()
    value = validate_api_key(raw) if raw else ''
    path = Path(CREDENTIALS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    if value:
        payload = {'protected_api_key': protect_secret(value)}
    else:
        payload = {}
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')
    os.replace(str(tmp), str(path))


def load_api_key():
    try:
        data = json.loads(Path(CREDENTIALS_FILE).read_text(encoding='utf-8'))
        return normalize_api_key(
            unprotect_secret(data.get('protected_api_key')))
    except Exception:
        return ''


def has_api_key():
    return bool(load_api_key())


def load_state():
    try:
        data = json.loads(Path(STATE_FILE).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state):
    path = Path(STATE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')
    os.replace(str(tmp), str(path))


def account_fingerprint(api_key):
    raw = (
        'user-breeze:' + normalize_api_key(api_key)
    ).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:20]


def normalize_name(value):
    value = unicodedata.normalize('NFKC', str(value or '')).strip()
    if text_normalizer is not None:
        value = text_normalizer.simplify(value)
    value = re.sub(r'\s+', '', value).casefold()
    return value


def _role_names(info):
    names = [info.get('speaker')]
    for alias in info.get('aliases') or []:
        if any('\u4e00' <= char <= '\u9fff' for char in str(alias)):
            names.append(alias)
    return [name for name in dict.fromkeys(
        normalize_name(name) for name in names) if name]


def discover_personal_voices(obj_map, api_key, client_factory=None,
                             page_size=100):
    """Return exact personal-voice name matches for known roles."""
    api_key = validate_api_key(api_key)
    if client_factory is None:
        from breeze_blue import BreezeBlue
        client = BreezeBlue(api_key=api_key, timeout=20)
    else:
        client = client_factory(api_key)

    voices = []
    token = ''
    seen_tokens = set()
    while True:
        try:
            result = client.voices.search(
                voice_type='personal',
                page_size=page_size,
                next_page_token=token or None,
            )
        except Exception as exc:
            status = int(getattr(exc, 'status_code', 0) or 0)
            code = str(getattr(exc, 'code', '') or '').upper()
            name = type(exc).__name__
            if status == 401 or code.startswith('AUTH_') or \
                    name == 'AuthenticationError':
                raise UserVoiceAuthError(
                    'Breeze 鉴权失败：请确认填写的是有效的开发者 API Key'
                    '（以 brz_ 开头），且该 Key 未被撤销或停用。') from exc
            if status == 403 or name == 'ForbiddenError':
                raise UserVoiceAuthError(
                    'Breeze 拒绝访问个人音色：请确认 API Key 属于保存这些'
                    '音色的同一账号，且该 Key 未被停用。') from exc
            raise
        if not isinstance(result, dict):
            break
        voices.extend(result.get('voices') or [])
        token = str(
            result.get('next_page_token')
            or result.get('nextPageToken') or '')
        if not token:
            break
        if token in seen_tokens:
            break
        seen_tokens.add(token)

    by_name = {}
    for voice in voices:
        name = normalize_name(voice.get('name'))
        voice_id = str(voice.get('voice_id') or '')
        if name and voice_id:
            by_name.setdefault(name, []).append(voice)

    matches = {}
    ambiguous_matches = {}
    for oid, info in (obj_map or {}).items():
        for name in _role_names(info or {}):
            candidates = by_name.get(name) or []
            if not candidates:
                continue
            if len(candidates) > 1:
                ambiguous_matches[oid] = {
                    'speaker': str((info or {}).get('speaker') or ''),
                    'voice_name': str(
                        (candidates[0] or {}).get('name') or ''),
                    'candidate_count': len(candidates),
                    'candidates': [
                        {
                            'voice_id': str(
                                (voice or {}).get('voice_id') or ''),
                            'voice_name': str(
                                (voice or {}).get('name') or ''),
                        }
                        for voice in candidates
                    ],
                }
                break
            voice = candidates[0]
            matches[oid] = {
                'voice_id': str(voice.get('voice_id') or ''),
                'voice_name': str(voice.get('name') or ''),
                'speaker': str((info or {}).get('speaker') or ''),
                'same_name_count': len(candidates),
            }
            break
    return {
        'version': 1,
        'account_fingerprint': account_fingerprint(api_key),
        'scanned_at': int(time.time()),
        'personal_voice_count': len(voices),
        'matches': matches,
        'ambiguous_matches': ambiguous_matches,
        'unmatched_role_count': max(
            0, len(obj_map or {}) - len(matches) - len(ambiguous_matches)),
    }
