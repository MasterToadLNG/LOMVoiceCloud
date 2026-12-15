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


def protect_secret(secret):
    return secret_store.protect_secret(secret)


def unprotect_secret(value):
    return secret_store.unprotect_secret(value)


def save_api_key(api_key):
    value = str(api_key or '').strip()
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
        return unprotect_secret(data.get('protected_api_key'))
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
    raw = ('user-breeze:' + str(api_key or '')).encode('utf-8')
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
    if not api_key:
        raise ValueError('Breeze API Key 不能为空')
    if client_factory is None:
        from breeze_blue import BreezeBlue
        client = BreezeBlue(api_key=api_key, timeout=20)
    else:
        client = client_factory(api_key)

    voices = []
    token = ''
    while True:
        result = client.voices.search(
            voice_type='personal',
            page_size=page_size,
            next_page_token=token or None,
        )
        if not isinstance(result, dict):
            break
        voices.extend(result.get('voices') or [])
        token = str(
            result.get('next_page_token')
            or result.get('nextPageToken') or '')
        if not token:
            break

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
