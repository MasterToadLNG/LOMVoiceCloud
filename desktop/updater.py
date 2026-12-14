# -*- coding: utf-8 -*-
"""Secure product update download and handoff helpers."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import urljoin, urlparse

import requests

ENGINE = Path(__file__).resolve().parent.parent / 'engine'
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import privacy


class UpdateError(RuntimeError):
    pass


def safe_version(value):
    version = str(value or '').strip()
    if not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z._-]{0,63}', version):
        raise UpdateError('服务端返回了无效的版本号')
    return version


def update_filename(version):
    return 'LOMVoiceCloud-Setup-%s.exe' % safe_version(version)


def patch_filename(base_version, version):
    return 'LOMVoiceCloud-Patch-%s-to-%s.zip' % (
        safe_version(base_version), safe_version(version))


def _download_url_for(base, item, default_path):
    raw = str(item.get('download_url') or default_path).strip()
    resolved = urljoin(base.rstrip('/') + '/', raw)
    expected = urlparse(base)
    actual = urlparse(resolved)
    if (actual.scheme.lower(), actual.netloc.lower()) != (
            expected.scheme.lower(), expected.netloc.lower()):
        raise UpdateError('更新下载地址不是当前网关')
    return resolved


def _download_url(base, release):
    return _download_url_for(
        base, release, '/test/product/download')


def _expected_sha256(item):
    value = str(item.get('sha256') or '').strip().lower()
    if not re.fullmatch(r'[0-9a-f]{64}', value):
        raise UpdateError('服务端未提供有效的安装包 SHA256')
    return value


def incremental_metadata(release, current_version):
    """Return a usable patch descriptor for the exact installed version."""
    release = release or {}
    value = release.get('incremental')
    if not isinstance(value, dict):
        return None
    base_version = safe_version(value.get('base_version'))
    if base_version != str(current_version or '').strip():
        return None
    target_version = safe_version(release.get('version'))
    item = dict(value)
    item['base_version'] = base_version
    item['version'] = target_version
    item['sha256'] = _expected_sha256(item)
    try:
        item['file_size'] = int(item.get('file_size') or 0)
    except (TypeError, ValueError):
        raise UpdateError('增量更新包大小无效')
    if item['file_size'] <= 0:
        raise UpdateError('增量更新包大小无效')
    return item


def file_sha256(path):
    digest = sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def cleanup_old_installers(destination_dir, keep=2):
    destination_dir = Path(destination_dir)
    installers = []
    for prefix in ('LOMVoiceCloud', 'HuoxiaPeiyin'):
        for partial in destination_dir.glob(
                prefix + '-Setup-*.exe.part'):
            try:
                partial.unlink()
            except OSError:
                pass
        installers.extend(
            destination_dir.glob(prefix + '-Setup-*.exe'))
    installers.sort(
        key=lambda path: path.stat().st_mtime,
        reverse=True)
    for path in installers[max(1, int(keep)):]:
        try:
            path.unlink()
        except OSError:
            pass


def download_update(
        base, token, release, destination_dir,
        verify=True, progress=None, session=None):
    """Download and verify an update, returning the final installer path."""
    if not token:
        raise UpdateError('缺少更新下载凭据')
    version = safe_version(release.get('version'))
    expected_hash = _expected_sha256(release)
    try:
        expected_size = int(release.get('file_size') or 0)
    except (TypeError, ValueError):
        expected_size = 0
    if expected_size < 0:
        raise UpdateError('服务端返回了无效的安装包大小')

    destination_dir = Path(destination_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)
    target = destination_dir / update_filename(version)
    partial = target.with_suffix(target.suffix + '.part')
    if partial.exists():
        partial.unlink()

    client = session or requests
    try:
        response = client.get(
            _download_url(base, release),
            headers={'Authorization': 'Bearer ' + token},
            timeout=(15, 120),
            verify=verify,
            allow_redirects=False,
            stream=True)
        if response.status_code in (401, 403):
            raise UpdateError('更新下载鉴权失败，请重新验证邀请码')
        if response.status_code == 404:
            raise UpdateError('服务端更新安装包不存在')
        if 300 <= response.status_code < 400:
            raise UpdateError('更新下载发生未允许的重定向')
        response.raise_for_status()

        digest = sha256()
        received = 0
        last_percent = -1
        with partial.open('wb') as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if expected_size and received > expected_size:
                    raise UpdateError('下载内容超过服务端声明的大小')
                if progress:
                    if expected_size:
                        percent = min(100, int(received * 100 / expected_size))
                    else:
                        percent = -1
                    if percent != last_percent:
                        progress(received, expected_size, percent)
                        last_percent = percent
            handle.flush()
            os.fsync(handle.fileno())

        if expected_size and received != expected_size:
            raise UpdateError(
                '安装包大小不一致：收到 %d 字节，应为 %d 字节'
                % (received, expected_size))
        actual_hash = digest.hexdigest()
        if actual_hash.lower() != expected_hash:
            raise UpdateError('安装包 SHA256 校验失败')
        os.replace(str(partial), str(target))
        cleanup_old_installers(destination_dir)
        return target
    except UpdateError:
        raise
    except requests.RequestException as exc:
        raise UpdateError('下载更新失败：%s' % privacy.redact_gateway_text(
            exc, base, product_mode=True))
    except Exception as exc:
        raise UpdateError('下载更新失败：%s' % privacy.redact_gateway_text(
            exc, base, product_mode=True))
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass


def cleanup_old_patches(destination_dir, keep=2):
    destination_dir = Path(destination_dir)
    patches = []
    for prefix in ('LOMVoiceCloud', 'HuoxiaPeiyin'):
        for partial in destination_dir.glob(
                prefix + '-Patch-*.zip.part'):
            try:
                partial.unlink()
            except OSError:
                pass
        patches.extend(destination_dir.glob(prefix + '-Patch-*.zip'))
    patches.sort(
        key=lambda path: path.stat().st_mtime,
        reverse=True)
    for path in patches[max(1, int(keep)):]:
        try:
            path.unlink()
        except OSError:
            pass


def download_incremental(
        base, token, release, current_version, destination_dir,
        verify=True, progress=None, session=None):
    """Download and verify a patch for the exact current version."""
    if not token:
        raise UpdateError('缺少更新下载凭据')
    item = incremental_metadata(release, current_version)
    if item is None:
        raise UpdateError('当前版本没有可用增量更新')
    expected_hash = item['sha256']
    expected_size = item['file_size']
    destination_dir = Path(destination_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)
    target = destination_dir / patch_filename(
        item['base_version'], item['version'])
    partial = target.with_suffix(target.suffix + '.part')
    if partial.exists():
        partial.unlink()

    client = session or requests
    try:
        response = client.get(
            _download_url_for(
                base, item, '/test/product/patch'),
            headers={'Authorization': 'Bearer ' + token},
            timeout=(15, 120),
            verify=verify,
            allow_redirects=False,
            stream=True)
        if response.status_code in (401, 403):
            raise UpdateError('增量更新下载鉴权失败，请重新验证邀请码')
        if response.status_code == 404:
            raise UpdateError('服务端增量更新包不存在')
        if 300 <= response.status_code < 400:
            raise UpdateError('增量更新下载发生未允许的重定向')
        response.raise_for_status()
        digest = sha256()
        received = 0
        last_percent = -1
        with partial.open('wb') as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if received > expected_size:
                    raise UpdateError('增量更新包超过声明大小')
                percent = min(100, int(received * 100 / expected_size))
                if progress and percent != last_percent:
                    progress(received, expected_size, percent)
                    last_percent = percent
            handle.flush()
            os.fsync(handle.fileno())
        if received != expected_size:
            raise UpdateError('增量更新包大小不一致')
        if digest.hexdigest().lower() != expected_hash:
            raise UpdateError('增量更新包 SHA256 校验失败')
        os.replace(str(partial), str(target))
        cleanup_old_patches(destination_dir)
        return target
    except UpdateError:
        raise
    except requests.RequestException as exc:
        raise UpdateError('下载增量更新失败：%s' % privacy.redact_gateway_text(
            exc, base, product_mode=True))
    except Exception as exc:
        raise UpdateError('下载增量更新失败：%s' % privacy.redact_gateway_text(
            exc, base, product_mode=True))
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass


def launch_update(
        installer_path, install_root, ui_pid,
        expected_sha256='', expected_size=0):
    """Start the downloaded installer in update mode and return its process."""
    installer = Path(installer_path).resolve()
    install_root = Path(install_root).resolve()
    if not installer.is_file():
        raise UpdateError('更新安装包不存在')
    if expected_size and installer.stat().st_size != int(expected_size):
        raise UpdateError('更新安装包大小校验失败')
    if expected_sha256 and file_sha256(installer).lower() != str(
            expected_sha256).lower():
        raise UpdateError('更新安装包 SHA256 校验失败')
    if not (install_root / 'app').is_dir():
        raise UpdateError('无法定位当前安装目录')
    try:
        pid = int(ui_pid)
    except (TypeError, ValueError):
        raise UpdateError('当前 UI 进程 ID 无效')
    if pid <= 0:
        raise UpdateError('当前 UI 进程 ID 无效')

    flags = 0
    if os.name == 'nt':
        flags = (
            getattr(subprocess, 'DETACHED_PROCESS', 0)
            | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    return subprocess.Popen(
        [
            str(installer),
            '--update',
            '/D=%s' % install_root,
            '--pid=%d' % pid,
        ],
        cwd=str(installer.parent),
        close_fds=True,
        creationflags=flags)


def launch_incremental_update(
        patch_path, install_root, ui_pid, base_version, version):
    """Copy the patch helper and launch it after the UI exits."""
    patch = Path(patch_path).resolve()
    install_root = Path(install_root).resolve()
    helper_source = ENGINE / 'apply_incremental_update.py'
    if not patch.is_file() or not helper_source.is_file():
        raise UpdateError('增量更新助手或补丁不存在')
    if not (install_root / 'app').is_dir():
        raise UpdateError('无法定位当前安装目录')
    try:
        pid = int(ui_pid)
    except (TypeError, ValueError):
        raise UpdateError('当前 UI 进程 ID 无效')
    if pid <= 0:
        raise UpdateError('当前 UI 进程 ID 无效')
    helper = patch.parent / (
        'apply-incremental-%s.py' % safe_version(version))
    shutil.copy2(helper_source, helper)
    flags = 0
    if os.name == 'nt':
        flags = (
            getattr(subprocess, 'DETACHED_PROCESS', 0)
            | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    return subprocess.Popen(
        [
            sys.executable,
            str(helper),
            '--patch', str(patch),
            '--install-root', str(install_root),
            '--pid', str(pid),
            '--base-version', safe_version(base_version),
            '--version', safe_version(version),
        ],
        cwd=str(patch.parent),
        close_fds=True,
        creationflags=flags)
