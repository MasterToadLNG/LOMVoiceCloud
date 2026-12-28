# -*- coding: utf-8 -*-
"""Product/runtime path and configuration helpers.

Development keeps using the source tree's ``data`` directory. A packaged
product sets ``HUOXIA_PRODUCT=1`` (or ships ``product.json``) and stores
user-writable runtime data under ``%LOCALAPPDATA%\\HuoxiaPeiyin``.
"""
from pathlib import Path
import gzip
import json
import os
import secrets

import secret_store


APP_ROOT = Path(__file__).resolve().parent.parent
PRODUCT_MARKER = APP_ROOT / 'product.json'
DEFAULT_PLAYBACK_VOLUME_PERCENT = 100
MAX_PLAYBACK_VOLUME_PERCENT = 125
DEFAULT_PLAYBACK_SPEED = 1.0
MIN_PLAYBACK_SPEED = 0.5
MAX_PLAYBACK_SPEED = 3.0
DEFAULT_AUTO_PLAY = False


def _env_path(name):
    value = os.environ.get(name)
    return Path(value).expanduser().resolve() if value else None


def product_mode():
    value = os.environ.get('HUOXIA_PRODUCT')
    if value is not None:
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return PRODUCT_MARKER.exists()


def static_root():
    return APP_ROOT


def static_data_dir():
    return static_root() / 'data'


def user_root():
    explicit = _env_path('HUOXIA_USER_ROOT')
    if explicit:
        return explicit
    local = os.environ.get('LOCALAPPDATA')
    if local:
        return Path(local).expanduser().resolve() / 'HuoxiaPeiyin'
    return Path.home() / '.huoxiapeiyin'


def user_data_dir():
    """Writable data directory used for lines, logs, SQLite and WAV cache."""
    explicit = _env_path('HUOXIA_USER_DATA')
    if explicit:
        return explicit
    configured = load_config().get('user_data_dir')
    if configured:
        return Path(str(configured)).expanduser().resolve()
    if product_mode():
        return user_root() / 'data'
    return static_data_dir()


def voice_dir():
    return static_data_dir() / 'voices'


def audio_dir():
    return user_data_dir() / 'audio'


def runtime_file(name):
    return user_data_dir() / name


def static_file(*parts):
    return static_data_dir().joinpath(*parts)


def static_asset_file(*parts):
    """Prefer a compressed product asset when the raw file is absent."""
    path = static_file(*parts)
    compressed = Path(str(path) + '.gz')
    return compressed if not path.exists() and compressed.is_file() else path


def open_static_text(*parts, encoding='utf-8'):
    path = static_asset_file(*parts)
    if path.suffix.lower() == '.gz':
        return gzip.open(path, 'rt', encoding=encoding)
    return path.open('r', encoding=encoding)


def load_static_json(*parts):
    with open_static_text(*parts) as handle:
        return json.load(handle)


def config_path():
    explicit = _env_path('HUOXIA_CONFIG')
    return explicit or (user_root() / 'config.json')


def load_config():
    path = config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return {}
        protected = str(
            data.get('gateway_invite_code_protected') or '')
        if protected:
            try:
                data['gateway_invite_code'] = secret_store.unprotect_secret(
                    protected)
            except Exception:
                data.setdefault('gateway_invite_code', '')
        plain = str(data.get('gateway_invite_code') or '')
        if plain and not protected:
            try:
                data['gateway_invite_code_protected'] = (
                    secret_store.protect_secret(plain))
                persisted = dict(data)
                persisted.pop('gateway_invite_code', None)
                _write_config_data(path, persisted)
            except Exception:
                pass
        return data
    except Exception:
        return {}


def playback_volume_percent():
    """Return the global playback gain, capped before it can distort output."""
    value = os.environ.get('HUOXIA_PLAYBACK_VOLUME')
    if value is None:
        value = load_config().get('playback_volume_percent')
    try:
        percent = float(value)
    except (TypeError, ValueError):
        percent = DEFAULT_PLAYBACK_VOLUME_PERCENT
    return max(0, min(MAX_PLAYBACK_VOLUME_PERCENT, int(round(percent))))


def playback_speed():
    """Return the global local playback speed, clamped to 0.5-3.0."""
    value = os.environ.get('HUOXIA_PLAYBACK_SPEED')
    if value is None:
        value = load_config().get('playback_speed')
    try:
        speed = float(value)
    except (TypeError, ValueError):
        speed = DEFAULT_PLAYBACK_SPEED
    if speed != speed or speed in (float('inf'), float('-inf')):
        speed = DEFAULT_PLAYBACK_SPEED
    return round(
        max(MIN_PLAYBACK_SPEED, min(MAX_PLAYBACK_SPEED, speed)), 2)


def auto_play_enabled():
    """Return whether linear-story audio completion advances one dialogue."""
    value = os.environ.get('HUOXIA_AUTO_PLAY')
    if value is None:
        value = load_config().get('auto_play_enabled', DEFAULT_AUTO_PLAY)
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def mod_prefetch_enabled():
    """Return whether the user explicitly allowed paid MOD prefetch."""
    value = os.environ.get('HUOXIA_MOD_PREFETCH')
    if value is None:
        value = load_config().get('mod_prefetch_enabled', False)
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def product_info():
    """Read build-time product metadata shipped beside the app."""
    candidates = [
        APP_ROOT / 'product.json',
        APP_ROOT.parent / 'product.json',
    ]
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


def configured_gateway_url():
    """Return the build-configured gateway URL, if this is a product build."""
    return str(product_info().get('gateway_url') or '').strip().rstrip('/')


def configured_gateway_ca():
    """Return the optional CA bundle used to verify the gateway."""
    value = (
        os.environ.get('HUOXIA_GATEWAY_CA')
        or load_config().get('gateway_ca_path')
        or product_info().get('gateway_ca')
        or '').strip()
    if not value:
        return ''
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = APP_ROOT / path
    return str(path)


def gateway_verify():
    """Return a requests-compatible verify value."""
    return configured_gateway_ca() or True


def save_config(values):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    current = load_config()
    current.update(values or {})
    if 'gateway_invite_code' in current:
        invite = str(current.pop('gateway_invite_code') or '').strip()
        if invite:
            current['gateway_invite_code_protected'] = (
                secret_store.protect_secret(invite))
        else:
            current.pop('gateway_invite_code_protected', None)
    _write_config_data(path, current)
    return path


def _write_config_data(path, current):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(
        json.dumps(current, ensure_ascii=False, indent=2),
        encoding='utf-8')
    os.replace(str(tmp), str(path))


def ensure_client_id():
    """Return a stable per-install client identity."""
    configured = str(load_config().get('client_id') or '').strip()
    if configured:
        return configured
    value = 'client-' + secrets.token_hex(12)
    save_config({'client_id': value})
    return value


def ensure_runtime_layout():
    data = user_data_dir()
    data.mkdir(parents=True, exist_ok=True)
    (data / 'audio').mkdir(parents=True, exist_ok=True)
    (data / 'prompts').mkdir(parents=True, exist_ok=True)
    return data


def game_path():
    value = os.environ.get('HUOXIA_GAME_PATH')
    if value:
        return str(Path(value).expanduser().resolve())
    config = load_config()
    return str(config.get('game_path') or '')


def _key_from_files():
    for candidate in ('breeze_api_key.txt', 'breeze_key.txt', 'api_key.txt'):
        path = voice_dir() / candidate
        if path.exists():
            try:
                value = path.read_text(encoding='utf-8').strip()
            except Exception:
                value = ''
            if value:
                return value
    return ''


def breeze_api_key():
    return (
        os.environ.get('BREEZE_API_KEY')
        or os.environ.get('BREEZE_KEY')
        or str(load_config().get('breeze_api_key') or '').strip()
        or _key_from_files()
    )
