# -*- coding: utf-8 -*-
"""Install, repair and safely remove the bundled BepInEx runtime."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile
import time
import zipfile


BEPINEX_VERSION = '5.4.23.2'
PACKAGE_NAME = 'BepInEx_win_x64_5.4.23.2.zip'
PACKAGE_SHA256 = (
    'f752ce4e838f4c305b9da1404b6745f2cff23b8bfd494f79f0c84d0a01f59b46')
MANIFEST_NAME = 'bepinex_install_manifest.json'
BACKUP_DIR_NAME = 'bepinex_backups'
PLUGIN_NAME = 'LomVoiceSpy.dll'
PLUGIN_PATH_FILE = 'LomVoiceSpy.path.txt'

REQUIRED_FILES = (
    '.doorstop_version',
    'doorstop_config.ini',
    'winhttp.dll',
    'BepInEx/core/BepInEx.dll',
    'BepInEx/core/BepInEx.Preloader.dll',
    'BepInEx/core/0Harmony.dll',
)
BEPINEX5_REQUIRED_FILES = REQUIRED_FILES
BEPINEX6_REQUIRED_FILES = (
    'doorstop_config.ini',
    'winhttp.dll',
    'BepInEx/core/0Harmony.dll',
    'BepInEx/core/BepInEx.Core.dll',
    'BepInEx/core/BepInEx.Preloader.Core.dll',
    'BepInEx/core/BepInEx.Unity.Mono.Preloader.dll',
    'BepInEx/core/BepInEx.Unity.Mono.dll',
)
LOMASSISTANT_PLUGIN = 'BepInEx/plugins/LOMAssistant/LOMAssistant.dll'
DOORSTOP_TARGET = re.compile(
    r'(?im)^\s*target_assembly\s*=\s*(.*?)\s*$')
ROOT_INSTALL_FILES = {
    '.doorstop_version',
    'doorstop_config.ini',
    'winhttp.dll',
}
MATCH_FILES = (
    'winhttp.dll',
    'BepInEx/core/BepInEx.dll',
    'BepInEx/core/0Harmony.dll',
)


class BepInExInstallError(RuntimeError):
    pass


def _digest_file(path):
    digest = sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def package_path(app_root):
    app_root = Path(app_root)
    candidates = (
        app_root / 'bepinex' / PACKAGE_NAME,
        app_root / 'vendor' / 'bepinex' / PACKAGE_NAME,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def game_key(game_dir):
    normalized = os.path.normcase(str(Path(game_dir).resolve()))
    return sha256(normalized.encode('utf-8')).hexdigest()[:20]


def manifest_path(user_root):
    return Path(user_root) / MANIFEST_NAME


def _load_manifest(user_root):
    path = manifest_path(user_root)
    if not path.is_file():
        return {'version': 1, 'games': {}}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise BepInExInstallError('运行组件安装清单损坏：%s' % exc)
    if not isinstance(data, dict):
        raise BepInExInstallError('运行组件安装清单格式无效')
    games = data.get('games')
    if not isinstance(games, dict):
        data['games'] = {}
    data['version'] = 1
    return data


def _save_manifest(user_root, data):
    user_root = Path(user_root)
    user_root.mkdir(parents=True, exist_ok=True)
    path = manifest_path(user_root)
    if not data.get('games'):
        if path.exists():
            path.unlink()
        return
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding='utf-8')
    os.replace(str(temporary), str(path))


def _safe_relative(name):
    relative = PurePosixPath(str(name).replace('\\', '/'))
    if (relative.is_absolute() or not relative.parts
            or '..' in relative.parts):
        raise BepInExInstallError('BepInEx 安装包包含非法路径')
    return Path(*relative.parts)


def _is_within(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def _package_entries(archive):
    entries = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        relative = _safe_relative(info.filename)
        normalized = relative.as_posix()
        if (normalized not in ROOT_INSTALL_FILES
                and not normalized.startswith('BepInEx/core/')):
            continue
        entries.append((relative, archive.read(info)))
    if not entries:
        raise BepInExInstallError('BepInEx 安装包为空')
    return entries


def _verify_package(path):
    path = Path(path)
    if not path.is_file():
        raise BepInExInstallError('产品未内置 BepInEx 安装包')
    actual = _digest_file(path)
    if actual.lower() != PACKAGE_SHA256:
        raise BepInExInstallError(
            'BepInEx 安装包 SHA256 校验失败：%s' % actual)
    try:
        with zipfile.ZipFile(path) as archive:
            return _package_entries(archive)
    except zipfile.BadZipFile as exc:
        raise BepInExInstallError('BepInEx 安装包损坏：%s' % exc)


def _bundle_match(game_dir, entries):
    expected = {
        relative.as_posix(): data
        for relative, data in entries
        if relative.as_posix() in MATCH_FILES
    }
    for relative, data in expected.items():
        target = Path(game_dir) / _safe_relative(relative)
        if not target.is_file() or target.read_bytes() != data:
            return False
    return bool(expected)


def _doorstop_target(game_dir):
    path = Path(game_dir) / 'doorstop_config.ini'
    try:
        text = path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return ''
    match = DOORSTOP_TARGET.search(text)
    if not match:
        return ''
    return match.group(1).strip().strip('"').strip("'").replace('\\', '/')


def detect_runtime(game_dir):
    """Detect the active BepInEx generation without modifying game files."""
    game_dir = Path(game_dir)
    target = _doorstop_target(game_dir)
    target_lower = target.casefold().lstrip('./')
    core = game_dir / 'BepInEx' / 'core'
    has_bepinex6_marker = any(
        (core / name).is_file()
        for name in (
            'BepInEx.Core.dll',
            'BepInEx.Preloader.Core.dll',
            'BepInEx.Unity.Mono.Preloader.dll',
            'BepInEx.Unity.Mono.dll',
        ))
    has_bepinex5_marker = any(
        (core / name).is_file()
        for name in ('BepInEx.dll', 'BepInEx.Preloader.dll'))
    if ('bepinex.unity.mono.preloader.dll' in target_lower
            or has_bepinex6_marker):
        runtime_kind = 'bepinex6'
        required = BEPINEX6_REQUIRED_FILES
    elif ('bepinex/core/bepinex.preloader.dll' in target_lower
          or has_bepinex5_marker):
        runtime_kind = 'bepinex5'
        required = BEPINEX5_REQUIRED_FILES
    elif target_lower or (game_dir / 'winhttp.dll').is_file():
        runtime_kind = 'unknown'
        required = ('doorstop_config.ini', 'winhttp.dll')
    else:
        runtime_kind = 'none'
        required = BEPINEX5_REQUIRED_FILES
    missing = [
        relative for relative in required
        if not (game_dir / _safe_relative(relative)).is_file()
    ]
    complete = runtime_kind in ('bepinex5', 'bepinex6') and not missing
    lomassistant_detected = (
        game_dir / _safe_relative(LOMASSISTANT_PLUGIN)).is_file()
    plugin_supported = bool(
        complete and runtime_kind in ('bepinex5', 'bepinex6'))
    return {
        'game_dir': str(game_dir),
        'runtime_kind': runtime_kind,
        'target_assembly': target,
        'complete': complete,
        'missing': missing,
        'lomassistant_detected': lomassistant_detected,
        'plugin_supported': plugin_supported,
    }


def inspect_runtime(app_root, game_dir):
    game_dir = Path(game_dir)
    package = package_path(app_root)
    detected = detect_runtime(game_dir)
    complete = detected['complete']
    bundle_match = False
    package_ready = package.is_file()
    package_error = ''
    if complete and package_ready and detected['runtime_kind'] == 'bepinex5':
        try:
            with zipfile.ZipFile(package) as archive:
                bundle_match = _bundle_match(
                    game_dir, _package_entries(archive))
        except Exception as exc:
            package_error = str(exc)
    return {
        **detected,
        'game_dir': str(game_dir),
        'package_path': str(package),
        'package_available': package_ready,
        'package_error': package_error,
        'bundle_match': bundle_match,
    }


def _new_game_entry(game_dir, runtime=None):
    game_dir = Path(game_dir).resolve()
    runtime = runtime or detect_runtime(game_dir)
    plugin_dir = game_dir / 'BepInEx' / 'plugins'
    runtime_kind = runtime.get('runtime_kind') or 'bepinex5'
    version = (
        BEPINEX_VERSION if runtime_kind == 'bepinex5'
        else ('bepinex6' if runtime_kind == 'bepinex6' else ''))
    return {
        'game_path': str(game_dir),
        'registered_at': int(time.time()),
        'bepinex_version': version,
        'runtime_kind': runtime_kind,
        'managed_runtime': False,
        'bepinex_preexisting': any(
            (game_dir / _safe_relative(relative)).is_file()
            for relative in (
                BEPINEX6_REQUIRED_FILES
                if runtime_kind == 'bepinex6'
                else BEPINEX5_REQUIRED_FILES)),
        'plugin_dir_created': not plugin_dir.is_dir(),
        'entries': [],
        'created_dirs': [],
    }


def register_game(game_dir, user_root):
    data = _load_manifest(user_root)
    key = game_key(game_dir)
    runtime = detect_runtime(game_dir)
    if key not in data['games']:
        data['games'][key] = _new_game_entry(game_dir, runtime)
        _save_manifest(user_root, data)
    elif runtime.get('runtime_kind') == 'bepinex6':
        entry = data['games'][key]
        if (entry.get('runtime_kind') != 'bepinex6'
                or entry.get('bepinex_version') != 'bepinex6'
                or entry.get('managed_runtime')):
            entry['runtime_kind'] = 'bepinex6'
            entry['bepinex_version'] = 'bepinex6'
            entry['managed_runtime'] = False
            _save_manifest(user_root, data)
    return data['games'][key]


def _ensure_parent(target, game_dir, created_dirs):
    game_dir = Path(game_dir)
    missing = []
    parent = Path(target).parent
    while parent != game_dir.parent and not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        directory.mkdir()
        relative = directory.relative_to(game_dir).as_posix()
        if relative not in created_dirs:
            created_dirs.append(relative)


def _write_atomic(target, content):
    temporary = target.with_name(
        target.name + '.tmp-%d' % os.getpid())
    try:
        with temporary.open('wb') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(target))
    finally:
        if temporary.exists():
            temporary.unlink()


def _restore_rollback(rollback_items):
    errors = []
    for target, existed, backup in reversed(rollback_items):
        try:
            if existed and backup and backup.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(backup), str(target))
            elif not existed and target.exists():
                target.unlink()
        except OSError as exc:
            errors.append('%s: %s' % (target, exc))
    return errors


def install_runtime(app_root, game_dir, user_root):
    game_dir = Path(game_dir).resolve()
    if not (game_dir / 'Mortal.exe').is_file():
        raise BepInExInstallError('游戏目录无效：%s' % game_dir)
    if not str(game_dir).isascii():
        raise BepInExInstallError(
            'BepInEx 5 无法可靠加载包含中文或其他非英文字符的游戏路径，'
            '请将游戏移动到纯英文路径后重试：%s' % game_dir)
    current_runtime = detect_runtime(game_dir)
    if current_runtime.get('runtime_kind') == 'bepinex6':
        raise BepInExInstallError(
            '检测到 BepInEx 6。为避免破坏 LOMAssistant，'
            '产品不会覆盖或降级为 BepInEx 5。')
    entries = _verify_package(package_path(app_root))
    data = _load_manifest(user_root)
    key = game_key(game_dir)
    entry = data['games'].get(key) or _new_game_entry(
        game_dir, current_runtime)
    by_path = {
        item.get('path'): item
        for item in entry.get('entries', [])
        if item.get('path')
    }
    backups_root = Path(user_root) / BACKUP_DIR_NAME / key
    created_dirs = list(entry.get('created_dirs') or [])
    rollback_items = []
    written = []

    Path(user_root).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
            prefix='huoxia-bepinex-rollback-',
            dir=str(user_root)) as rollback_temp:
        rollback_root = Path(rollback_temp)
        try:
            for index, (relative, content) in enumerate(entries):
                relative_text = relative.as_posix()
                target = game_dir / relative
                if not _is_within(target.parent, game_dir):
                    raise BepInExInstallError('BepInEx 目标路径越界')
                if target.is_symlink():
                    raise BepInExInstallError(
                        '拒绝覆盖符号链接：%s' % relative_text)
                existed = target.is_file()
                rollback_copy = None
                if existed:
                    rollback_copy = rollback_root / ('%03d.bin' % index)
                    shutil.copy2(str(target), str(rollback_copy))
                rollback_items.append(
                    (target, existed, rollback_copy))

                existing = by_path.get(relative_text)
                if existing is None:
                    if existed:
                        backup = backups_root / relative
                        backup.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(target), str(backup))
                        existing = {
                            'path': relative_text,
                            'state': 'replaced',
                            'backup': str(backup),
                        }
                    else:
                        existing = {
                            'path': relative_text,
                            'state': 'created',
                            'backup': '',
                        }
                    by_path[relative_text] = existing
                elif (existing.get('state') == 'replaced'
                      and not Path(existing.get('backup', '')).is_file()):
                    raise BepInExInstallError(
                        '原文件备份缺失，拒绝覆盖：%s' % relative_text)

                _ensure_parent(target, game_dir, created_dirs)
                if existed and target.read_bytes() == content:
                    continue
                _write_atomic(target, content)
                written.append(relative_text)
        except Exception as install_error:
            rollback_errors = _restore_rollback(rollback_items)
            if rollback_errors:
                raise BepInExInstallError(
                    '运行组件安装失败，且回滚不完整。备份目录：%s\n'
                    '安装错误：%s\n回滚错误：%s'
                    % (backups_root, install_error,
                       '; '.join(rollback_errors[:3])))
            raise

    entry['entries'] = sorted(
        by_path.values(), key=lambda item: item.get('path', ''))
    entry['created_dirs'] = created_dirs
    entry['bepinex_version'] = BEPINEX_VERSION
    entry['runtime_kind'] = 'bepinex5'
    entry['managed_runtime'] = True
    entry['updated_at'] = int(time.time())
    data['games'][key] = entry
    _save_manifest(user_root, data)
    return {
        'game_dir': str(game_dir),
        'written': written,
        'manifest': str(manifest_path(user_root)),
    }


def _remove_empty(path):
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    except OSError:
        pass


def _remove_plugin_files(game_dir):
    plugin_dir = Path(game_dir) / 'BepInEx' / 'plugins'
    for name in (PLUGIN_NAME, PLUGIN_PATH_FILE):
        path = plugin_dir / name
        if path.is_file():
            path.unlink()


def uninstall_game(game_dir, user_root):
    game_dir = Path(game_dir).resolve()
    data = _load_manifest(user_root)
    key = game_key(game_dir)
    entry = data['games'].get(key)
    runtime = detect_runtime(game_dir)
    preserve_bepinex6 = runtime.get('runtime_kind') == 'bepinex6'
    if entry and game_dir.is_dir():
        if not preserve_bepinex6:
            for item in reversed(entry.get('entries') or []):
                relative = _safe_relative(item.get('path'))
                target = game_dir / relative
                if item.get('state') == 'created':
                    if target.exists():
                        target.unlink()
                elif item.get('state') == 'replaced':
                    backup = Path(item.get('backup') or '')
                    if not backup.is_file():
                        raise BepInExInstallError(
                            '备份缺失，无法恢复：%s' % relative.as_posix())
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(backup), str(target))
        plugin_dir = game_dir / 'BepInEx' / 'plugins'
        _remove_plugin_files(game_dir)
        if not preserve_bepinex6:
            for relative in reversed(entry.get('created_dirs') or []):
                _remove_empty(game_dir / _safe_relative(relative))
            if entry.get('plugin_dir_created'):
                _remove_empty(plugin_dir)
            _remove_empty(game_dir / 'BepInEx')
        backup_root = Path(user_root) / BACKUP_DIR_NAME / key
        if backup_root.is_dir():
            shutil.rmtree(str(backup_root))
        _remove_empty(backup_root.parent)
        data['games'].pop(key, None)
        _save_manifest(user_root, data)
    else:
        if game_dir.is_dir():
            _remove_plugin_files(game_dir)
        if entry:
            data['games'].pop(key, None)
            _save_manifest(user_root, data)
    return {
        'game_dir': str(game_dir),
        'removed': bool(entry),
    }


def uninstall_all(user_root):
    data = _load_manifest(user_root)
    results = []
    for entry in list(data['games'].values()):
        game_dir = Path(entry.get('game_path') or '')
        results.append(uninstall_game(game_dir, user_root))
    if not results:
        try:
            config = json.loads(
                (Path(user_root) / 'config.json').read_text(
                    encoding='utf-8'))
            configured_game = str(config.get('game_path') or '').strip()
        except Exception:
            configured_game = ''
        if configured_game and Path(configured_game).is_dir():
            _remove_plugin_files(configured_game)
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--uninstall-all', action='store_true')
    parser.add_argument('--user-root', default='')
    args = parser.parse_args()
    if not args.uninstall_all:
        parser.error('only --uninstall-all is supported')
    if not args.user_root:
        parser.error('--user-root is required')
    try:
        uninstall_all(args.user_root)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
