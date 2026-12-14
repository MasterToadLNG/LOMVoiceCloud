# -*- coding: utf-8 -*-
"""Apply a verified file-level product patch after the UI process exits."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile


MANIFEST_NAME = 'incremental_manifest.json'
MAX_PATCH_FILES = 512
MAX_PATCH_FILE_BYTES = 32 * 1024 * 1024
MAX_PATCH_TOTAL_BYTES = 128 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200.0


class PatchError(RuntimeError):
    pass


def _json(path):
    with Path(path).open('r', encoding='utf-8') as handle:
        return json.load(handle)


def _sha256(path):
    digest = sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative_path(value):
    raw = str(value or '').replace('\\', '/').strip()
    path = Path(raw)
    if (not raw or path.is_absolute() or path.drive
            or any(part in ('', '.', '..') for part in path.parts)):
        raise PatchError('补丁包含不安全路径：%s' % raw)
    return Path(*path.parts)


def _target(root, relative):
    root = Path(root).resolve()
    target = (root / safe_relative_path(relative)).resolve()
    if target != root and root not in target.parents:
        raise PatchError('补丁目标超出安装目录：%s' % relative)
    return target


def extract_patch(patch_path, destination):
    destination = Path(destination)
    with zipfile.ZipFile(patch_path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_PATCH_FILES:
            raise PatchError('补丁文件数量超过安全上限')
        total_size = 0
        for info in entries:
            relative = safe_relative_path(info.filename)
            target = _target(destination, relative)
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise PatchError('补丁不允许符号链接：%s' % info.filename)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            size = max(0, int(info.file_size))
            total_size += size
            if size > MAX_PATCH_FILE_BYTES:
                raise PatchError(
                    '补丁单文件过大：%s' % info.filename)
            if total_size > MAX_PATCH_TOTAL_BYTES:
                raise PatchError('补丁解压总大小超过安全上限')
            compressed = max(0, int(info.compress_size))
            if size and (not compressed
                         or size / float(compressed) > MAX_COMPRESSION_RATIO):
                raise PatchError(
                    '补丁压缩比异常：%s' % info.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with archive.open(info) as source, target.open('wb') as output:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_PATCH_FILE_BYTES:
                        raise PatchError(
                            '补丁实际解压大小超过上限：%s'
                            % info.filename)
                    output.write(chunk)
    manifest_path = destination / MANIFEST_NAME
    if not manifest_path.is_file():
        raise PatchError('补丁缺少清单文件')
    return manifest_path


def verify_staged(staging, manifest):
    files = manifest.get('files')
    if not isinstance(files, list):
        raise PatchError('补丁文件清单无效')
    seen = set()
    for row in files:
        if not isinstance(row, dict):
            raise PatchError('补丁文件记录无效')
        relative = str(safe_relative_path(row.get('path')))
        if relative == MANIFEST_NAME or relative in seen:
            raise PatchError('补丁文件路径重复：%s' % relative)
        seen.add(relative)
        path = _target(staging, relative)
        if not path.is_file():
            raise PatchError('补丁缺少文件：%s' % relative)
        expected_size = int(row.get('size') or 0)
        if path.stat().st_size != expected_size:
            raise PatchError('补丁文件大小不一致：%s' % relative)
        expected_hash = str(row.get('sha256') or '').lower()
        if _sha256(path) != expected_hash:
            raise PatchError('补丁文件 SHA256 不一致：%s' % relative)
    deleted = manifest.get('deleted') or []
    if not isinstance(deleted, list):
        raise PatchError('补丁删除清单无效')
    for relative in deleted:
        safe_relative_path(relative)
    return files, deleted


def _copy_backup(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def apply_patch(patch_path, install_root, expected_base_version='',
                expected_version=''):
    install_root = Path(install_root).resolve()
    current_path = install_root / 'product.json'
    current = _json(current_path)
    current_version = str(current.get('product_version') or '')
    if expected_base_version and current_version != expected_base_version:
        raise PatchError(
            '当前版本不匹配：%s，补丁要求 %s'
            % (current_version, expected_base_version))

    with tempfile.TemporaryDirectory(
            prefix='huoxia-incremental-stage-') as temp:
        staging = Path(temp)
        manifest = _json(extract_patch(patch_path, staging))
        base_version = str(manifest.get('base_version') or '')
        target_version = str(manifest.get('version') or '')
        if base_version != current_version:
            raise PatchError(
                '补丁基线与当前版本不一致：%s != %s'
                % (base_version, current_version))
        if expected_base_version and base_version != expected_base_version:
            raise PatchError('补丁基线版本与发布信息不一致')
        if expected_version and target_version != expected_version:
            raise PatchError('补丁目标版本与发布信息不一致')
        files, deleted = verify_staged(staging, manifest)

        backup_root = install_root / (
            '.incremental-backup-%d' % int(time.time() * 1000))
        affected = []
        for row in files:
            affected.append(str(row['path']))
        affected.extend(str(path) for path in deleted)
        affected = list(dict.fromkeys(affected))

        try:
            for relative in affected:
                source = _target(install_root, relative)
                if source.is_file():
                    _copy_backup(
                        source,
                        _target(backup_root, relative))

            for row in files:
                relative = str(row['path'])
                source = _target(staging, relative)
                target = _target(install_root, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(target.name + '.update-tmp')
                shutil.copy2(source, temporary)
                os.replace(str(temporary), str(target))

            for relative in deleted:
                target = _target(install_root, str(relative))
                if target.is_file():
                    target.unlink()

            final = _json(current_path)
            if str(final.get('product_version') or '') != target_version:
                raise PatchError('更新后的 product.json 版本不正确')
            for row in files:
                target = _target(install_root, str(row['path']))
                if _sha256(target) != str(row['sha256']).lower():
                    raise PatchError(
                        '更新后文件校验失败：%s' % row['path'])
        except Exception:
            for relative in affected:
                target = _target(install_root, relative)
                backup = _target(backup_root, relative)
                try:
                    if backup.is_file():
                        _copy_backup(backup, target)
                    elif target.is_file():
                        target.unlink()
                except OSError:
                    pass
            raise
        finally:
            if backup_root.exists():
                try:
                    shutil.rmtree(backup_root)
                except OSError:
                    pass
        return target_version


def wait_for_pid(pid, timeout_seconds=120):
    pid = int(pid)
    if os.name == 'nt':
        import ctypes
        synchronize = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(
            synchronize, False, pid)
        if not handle:
            return
        try:
            ctypes.windll.kernel32.WaitForSingleObject(
                handle, max(0, int(timeout_seconds * 1000)))
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
        return
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.25)


def _launch(launcher):
    launcher = Path(launcher)
    if not launcher.is_file():
        return
    flags = 0
    if os.name == 'nt':
        flags = (
            getattr(subprocess, 'DETACHED_PROCESS', 0)
            | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    subprocess.Popen(
        [str(launcher)],
        cwd=str(launcher.parent),
        close_fds=True,
        creationflags=flags)


def _launcher_path(install_root):
    install_root = Path(install_root)
    for name in ('LOMVoiceCloud.exe', '启动器.exe'):
        candidate = install_root / name
        if candidate.is_file():
            return candidate
    return install_root / 'LOMVoiceCloud.exe'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--patch', required=True)
    parser.add_argument('--install-root', required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--base-version', default='')
    parser.add_argument('--version', default='')
    args = parser.parse_args()
    patch = Path(args.patch).resolve()
    install_root = Path(args.install_root).resolve()
    launcher = _launcher_path(install_root)
    try:
        wait_for_pid(args.pid)
        time.sleep(0.8)
        apply_patch(
            patch, install_root,
            expected_base_version=args.base_version,
            expected_version=args.version)
    except Exception:
        error_path = patch.parent / 'incremental_update_error.log'
        error_path.write_text(
            traceback.format_exc(), encoding='utf-8')
        _launch(launcher)
        return 1
    try:
        patch.unlink()
    except OSError:
        pass
    launcher = _launcher_path(install_root)
    _launch(launcher)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
