# -*- coding: utf-8 -*-
"""Build a privacy-conscious diagnostic ZIP for user bug reports."""
from datetime import datetime
from hashlib import sha256
import json
import locale
import os
from pathlib import Path
import platform
import re
import sys
import time
import zipfile

import compatibility_matrix
import maintenance_metrics
import privacy


MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_JSONL_LINES = 2000
SECRET_KEY_MARKERS = (
    'api_key', 'apikey', 'access_token', 'refresh_token', 'bearer',
    'authorization', 'invite_code', 'password', 'secret',
)
REDACT_KEYS = {
    'instr', 'instruction', 'design', 'prompt_components',
    'prompt_features', 'prompt_raw_length',
}
CONTENT_KEYS = {
    'text', 't', 'speaker', 'spk', 'speech_text', 'lookup_text',
    'dialogue', 'line',
}


def diagnostic_filename(product_version, now=None):
    current = now or datetime.now()
    version = str(product_version or 'dev').replace(' ', '_')
    return 'HuoxiaDiag_%s_%s.zip' % (
        current.strftime('%Y%m%d_%H%M%S'), version)


def _file_digest(path):
    digest = sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _tail_text(path, max_bytes=MAX_TEXT_BYTES):
    path = Path(path)
    if not path.is_file():
        return ''
    size = path.stat().st_size
    with path.open('rb') as handle:
        if size > max_bytes:
            handle.seek(size - max_bytes)
        data = handle.read()
    return data.decode('utf-8', errors='replace')


def _sanitize(value):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in SECRET_KEY_MARKERS):
                continue
            if lowered in REDACT_KEYS:
                result[lowered + '_redacted'] = True
                continue
            if lowered in CONTENT_KEYS:
                result[lowered + '_redacted'] = True
                if isinstance(item, str) and item:
                    result[lowered + '_length'] = len(item)
                    result[lowered + '_sha256'] = sha256(
                        item.encode('utf-8')).hexdigest()[:16]
                continue
            result[key] = _sanitize(item)
        return result
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    return value


def _replace_local_paths(value, replacements):
    if isinstance(value, dict):
        return {
            key: _replace_local_paths(item, replacements)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_replace_local_paths(item, replacements) for item in value]
    if not isinstance(value, str):
        return value
    text = value
    for source, placeholder in replacements:
        if source:
            text = re.sub(
                re.escape(source), lambda _match: placeholder, text,
                flags=re.I)
    return text


def _sanitize_ui_log(text, max_bytes=MAX_TEXT_BYTES):
    omitted = 0
    kept = []
    for line in str(text or '').splitlines():
        if ('当前' in line or '预读生成' in line
                or '当前台词' in line or '[预读' in line):
            omitted += 1
            continue
        kept.append(line)
    result = '\n'.join(kept)
    if len(result.encode('utf-8')) > max_bytes:
        result = result[-max_bytes:]
    prefix = 'dialog_lines_omitted=%d\n' % omitted
    return prefix + result + ('\n' if result else '')


def _sanitized_text_file(path, replacements):
    return _replace_local_paths(_tail_text(path), replacements)


def _sanitized_jsonl_tail(path, max_lines=MAX_JSONL_LINES):
    text = _tail_text(path)
    lines = text.splitlines()[-max_lines:]
    result = []
    for line in lines:
        if not line.strip():
            continue
        try:
            record = _sanitize(json.loads(line))
            result.append(json.dumps(record, ensure_ascii=False))
        except Exception as exc:
            result.append(json.dumps({
                'malformed': True,
                'sha256': sha256(line.encode('utf-8')).hexdigest()[:16],
                'length': len(line),
                'error': type(exc).__name__,
            }, ensure_ascii=False))
    return '\n'.join(result) + ('\n' if result else '')


def _product_file_summary(app_root):
    app_root = Path(app_root)
    install_root = app_root.parent
    candidates = (
        app_root / 'product.json',
        app_root / 'desktop' / 'app.py',
        app_root / 'desktop' / 'bepinex_install.py',
        app_root / 'desktop' / 'diagnostics.py',
        app_root / 'plugin' / 'bin' / 'LomVoiceSpy.dll',
        app_root / 'bepinex' / 'BepInEx_win_x64_5.4.23.2.zip',
        install_root / 'LOMVoiceCloud.exe',
        install_root / '启动器.exe',
        install_root / 'Uninstall.exe',
    )
    rows = []
    for path in candidates:
        row = {
            'path': str(path),
            'exists': path.is_file(),
        }
        if path.is_file():
            row['bytes'] = path.stat().st_size
            row['sha256'] = _file_digest(path)
        rows.append(row)
    return rows


def _bepinex_plugin_inventory(game_path, max_files=128):
    """List installed plugin DLLs with relative paths and content hashes."""
    if not game_path:
        return []
    plugin_root = Path(game_path) / 'BepInEx' / 'plugins'
    if not plugin_root.is_dir():
        return []
    try:
        candidates = sorted(
            plugin_root.rglob('*.dll'),
            key=lambda path: str(
                path.relative_to(plugin_root)).replace('\\', '/').lower())
    except Exception:
        return []
    rows = []
    for path in candidates[:max_files]:
        try:
            if not path.is_file():
                continue
            rows.append({
                'path': path.relative_to(plugin_root).as_posix(),
                'bytes': path.stat().st_size,
                'sha256': _file_digest(path),
            })
        except Exception:
            continue
    return rows


def _copy_optional_file(archive, source, arcname):
    source = Path(source)
    if not source.is_file():
        return False
    text = _tail_text(source)
    archive.writestr(arcname, text)
    return True


def export_bundle(
        output_path, app_root, user_root, user_data_dir,
        product_version='dev', game_path='', ui_log='',
        voice_process_running=False, gateway_url='', product_mode=False):
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix(output.suffix + '.tmp')
    if partial.exists():
        partial.unlink()

    app_root = Path(app_root)
    user_root = Path(user_root)
    user_data_dir = Path(user_data_dir)
    game_path = Path(game_path) if str(game_path or '').strip() else None

    bepinex_state = {}
    plugin_state = {}
    if game_path:
        try:
            from bepinex_install import inspect_runtime
            bepinex_state = inspect_runtime(app_root, game_path)
        except Exception as exc:
            bepinex_state = {'inspection_error': str(exc)}
    try:
        from plugin_install import game_process_ids, loaded_plugin_status
        game_pids = game_process_ids()
        plugin_state = loaded_plugin_status(
            user_data_dir, game_pids=game_pids)
    except Exception as exc:
        plugin_state = {'inspection_error': str(exc)}

    replacements = sorted([
        (str(app_root), '<APP_ROOT>'),
        (str(app_root.parent), '<INSTALL_ROOT>'),
        (str(user_data_dir), '<USER_DATA>'),
        (str(user_root), '<USER_ROOT>'),
        (str(game_path or ''), '<GAME_DIR>'),
        (str(Path.home()), '<USER_PROFILE>'),
    ], key=lambda item: len(item[0]), reverse=True)
    bepinex_plugins = _bepinex_plugin_inventory(game_path)
    maintenance = maintenance_metrics.summarize(
        user_data_dir, max_records=200)
    maintenance.get('log', {}).pop('last_error', None)
    compatibility = compatibility_matrix.runtime_match(bepinex_state)
    summary = {
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'product_version': str(product_version),
        'python': sys.version,
        'platform': platform.platform(),
        'system': platform.system(),
        'release': platform.release(),
        'version': platform.version(),
        'architecture': platform.architecture(),
        'machine': platform.machine(),
        'locale': locale.getpreferredencoding(False),
        'timezone': time.tzname,
        'app_root': str(app_root),
        'user_root': str(user_root),
        'user_data_dir': str(user_data_dir),
        'game_path': str(game_path or ''),
        'voice_process_running': bool(voice_process_running),
        'gateway_configured': bool(str(gateway_url or '').strip()),
        'gateway_host_sha256': privacy.gateway_fingerprint(gateway_url),
        'bepinex': bepinex_state,
        'bepinex_plugins': bepinex_plugins,
        'mod_compatibility': {
            'lomassistant_detected': any(
                'lomassistant' in str(row.get('path') or '').lower()
                for row in bepinex_plugins),
        },
        'plugin_runtime': plugin_state,
        'maintenance': maintenance,
        'compatibility': {
            'matrix_version': compatibility_matrix.MATRIX_VERSION,
            'current': compatibility,
        },
        'product_files': _product_file_summary(app_root),
    }
    summary = _replace_local_paths(_sanitize(summary), replacements)
    readme = (
        '活侠传云端配音诊断包\r\n'
        '========================\r\n\r\n'
        '本压缩包用于定位安装、更新、插件加载、配音音色和缓存问题。\r\n'
        '包含：产品版本、脱敏运行状态、BepInEx 插件清单、Hook 状态、'
        '缓存技术记录和产品关键文件哈希。\r\n\r\n'
        '不包含：config.json、邀请码、Breeze API Key、用户密钥、'
        '完整台词、说话人、本机绝对路径和原始游戏日志。\r\n'
        '请仅通过私密安全报告或私下渠道发送诊断包。\r\n'
    )

    try:
        with zipfile.ZipFile(
                partial, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('README.txt', readme)
            archive.writestr(
                'summary.json',
                json.dumps(summary, ensure_ascii=False, indent=2))
            archive.writestr(
                'ui/ui_visible.log',
                _replace_local_paths(
                    privacy.redact_gateway_text(
                        _sanitize_ui_log(ui_log),
                        gateway_url,
                        product_mode=product_mode),
                    replacements))
            archive.writestr(
                'logs/render_log.tail.jsonl',
                _sanitized_jsonl_tail(
                    user_data_dir / 'render_log.jsonl'))
            archive.writestr(
                'logs/lines.tail.jsonl',
                _sanitized_jsonl_tail(user_data_dir / 'lines.jsonl'))
            for source, arcname in (
                    (user_data_dir / 'plugin_runtime.json',
                     'state/plugin_runtime.json'),
                    (user_root / 'bepinex_install_manifest.json',
                     'state/bepinex_install_manifest.json')):
                if source.is_file():
                    archive.writestr(
                        arcname,
                        _sanitized_text_file(source, replacements))
            if game_path:
                _copy_optional_file(
                    archive, game_path / '.doorstop_version',
                    'state/doorstop_version.txt')
        os.replace(str(partial), str(output))
    finally:
        if partial.exists():
            partial.unlink()
    return output
