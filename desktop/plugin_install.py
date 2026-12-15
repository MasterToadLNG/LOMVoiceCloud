# -*- coding: utf-8 -*-
"""Install the bundled BepInEx dialogue capture plugin."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess


PLUGIN_NAME = 'LomVoiceSpy.dll'
PLUGIN_NAME_BEPINEX6 = 'LomVoiceSpy.BepInEx6.dll'
PATH_FILE_NAME = 'LomVoiceSpy.path.txt'
PLUGIN_VERSION = '0.1.6'


def _digest(path):
    path = Path(path)
    if not path.is_file():
        return ''
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_plugin(app_root, game_dir, data_dir, runtime_kind=''):
    app_root = Path(app_root).resolve()
    game_dir = Path(game_dir).resolve()
    data_dir = Path(data_dir).resolve()
    if not (game_dir / 'Mortal.exe').is_file():
        raise ValueError('游戏目录无效：%s' % game_dir)

    if not runtime_kind:
        try:
            import bepinex_install
            runtime_kind = bepinex_install.detect_runtime(
                game_dir).get('runtime_kind') or ''
        except Exception:
            runtime_kind = ''
    if runtime_kind == 'bepinex6':
        source_name = PLUGIN_NAME_BEPINEX6
    else:
        source_name = PLUGIN_NAME
    source = app_root / 'plugin' / 'bin' / source_name
    if not source.is_file():
        raise FileNotFoundError('产品插件不存在：%s' % source)
    target_dir = game_dir / 'BepInEx' / 'plugins'
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / PLUGIN_NAME
    copied = _digest(source) != _digest(target)
    if copied:
        temporary = target.with_suffix('.dll.tmp')
        shutil.copy2(str(source), str(temporary))
        temporary.replace(target)

    path_file = target_dir / PATH_FILE_NAME
    data_value = str(data_dir)
    current = ''
    try:
        current = path_file.read_text(encoding='utf-8').strip()
    except Exception:
        pass
    path_updated = current != data_value
    if path_updated:
        path_file.write_text(data_value + '\n', encoding='utf-8')
    return {
        'plugin_path': str(target),
        'data_dir': data_value,
        'copied': copied,
        'path_updated': path_updated,
        'runtime_kind': runtime_kind or 'bepinex5',
        'source_name': source_name,
    }


def is_game_running():
    return bool(game_process_ids())


def _parse_tasklist_pids(text):
    pids = set()
    for row in io.StringIO(text or ''):
        parts = [
            value.strip().strip('"')
            for value in row.strip().split(',')
        ]
        if len(parts) >= 2 and parts[0].lower() == 'mortal.exe':
            try:
                pids.add(int(parts[1]))
            except ValueError:
                continue
    return sorted(pids)


def game_process_ids():
    try:
        result = subprocess.run(
            [
                'tasklist', '/FI', 'IMAGENAME eq Mortal.exe',
                '/FO', 'CSV', '/NH',
            ],
            capture_output=True, text=True, encoding='utf-8',
            errors='replace',
            creationflags=(
                subprocess.CREATE_NO_WINDOW if hasattr(
                    subprocess, 'CREATE_NO_WINDOW') else 0))
        return _parse_tasklist_pids(result.stdout)
    except Exception:
        return []


def read_plugin_runtime(data_dir):
    try:
        payload = json.loads(
            (Path(data_dir) / 'plugin_runtime.json').read_text(
                encoding='utf-8'))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def loaded_plugin_version(data_dir):
    return str(read_plugin_runtime(data_dir).get('version') or '')


def loaded_plugin_status(data_dir, game_pids=None):
    runtime = read_plugin_runtime(data_dir)
    if game_pids is None:
        game_pids = game_process_ids()
    game_pids = sorted(set(int(pid) for pid in game_pids))
    try:
        runtime_pid = int(runtime.get('pid') or 0)
    except (TypeError, ValueError):
        runtime_pid = 0
    version = str(runtime.get('version') or '')
    valid = bool(
        game_pids
        and runtime_pid in game_pids
        and version == PLUGIN_VERSION)
    if not game_pids:
        reason = 'game-not-running'
    elif not runtime:
        reason = 'plugin-runtime-missing'
    elif runtime_pid not in game_pids:
        reason = 'plugin-not-loaded-in-current-game'
    elif version != PLUGIN_VERSION:
        reason = 'plugin-version-mismatch'
    else:
        reason = 'ok'
    return {
        'valid': valid,
        'reason': reason,
        'version': version,
        'runtime_pid': runtime_pid,
        'game_pids': game_pids,
        'runtime': runtime,
    }
