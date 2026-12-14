# -*- coding: utf-8 -*-
from hashlib import sha256
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'desktop'))

import updater


class FakeResponse:
    def __init__(self, content=b'', status_code=200):
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def iter_content(self, chunk_size=1024):
        for offset in range(0, len(self.content), chunk_size):
            yield self.content[offset:offset + chunk_size]


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.request = None

    def get(self, url, **kwargs):
        self.request = (url, kwargs)
        return self.response


class UpdaterTests(unittest.TestCase):
    def test_update_filename_is_safe(self):
        self.assertEqual(
            updater.update_filename('0.1.1'),
            'LOMVoiceCloud-Setup-0.1.1.exe')
        with self.assertRaises(updater.UpdateError):
            updater.update_filename('../outside')

    def test_download_update_verifies_hash_and_path(self):
        content = b'installer payload'
        release = {
            'version': '0.1.1',
            'download_url': '/test/product/download',
            'file_size': len(content),
            'sha256': sha256(content).hexdigest(),
        }
        response = FakeResponse(content)
        session = FakeSession(response)
        progress = []
        with tempfile.TemporaryDirectory() as temp:
            target = updater.download_update(
                'https://gateway.test',
                'token-123',
                release,
                temp,
                progress=lambda *args: progress.append(args),
                session=session)
            self.assertEqual(target.read_bytes(), content)
            self.assertEqual(target.name, 'LOMVoiceCloud-Setup-0.1.1.exe')
            self.assertEqual(
                session.request[0],
                'https://gateway.test/test/product/download')
            self.assertEqual(
                session.request[1]['headers']['Authorization'],
                'Bearer token-123')
            self.assertFalse(session.request[1]['allow_redirects'])
            self.assertTrue(progress)

    def test_download_update_rejects_redirect(self):
        release = {
            'version': '0.1.1',
            'file_size': 1,
            'sha256': '0' * 64,
        }
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(
                    updater.UpdateError, '重定向'):
                updater.download_update(
                    'https://gateway.test',
                    'token',
                    release,
                    temp,
                    session=FakeSession(FakeResponse(status_code=302)))

    def test_download_update_rejects_hash_mismatch(self):
        release = {
            'version': '0.1.1',
            'file_size': 4,
            'sha256': '0' * 64,
        }
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(
                    updater.UpdateError, 'SHA256'):
                updater.download_update(
                    'https://gateway.test',
                    'token',
                    release,
                    temp,
                    session=FakeSession(FakeResponse(b'bad!')))
            self.assertEqual(
                list(Path(temp).glob('*.part')),
                [])

    def test_download_update_rejects_cross_origin_url(self):
        release = {
            'version': '0.1.1',
            'download_url': 'https://evil.test/setup.exe',
            'sha256': '0' * 64,
        }
        session = FakeSession(FakeResponse())
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(
                    updater.UpdateError, '不是当前网关'):
                updater.download_update(
                    'https://gateway.test',
                    'token',
                    release,
                    temp,
                    session=session)
        self.assertIsNone(session.request)

    def test_incremental_metadata_requires_exact_base_version(self):
        patch = b'patch'
        release = {
            'version': '0.8.1',
            'incremental': {
                'base_version': '0.8.0',
                'file_size': len(patch),
                'sha256': sha256(patch).hexdigest(),
            },
        }
        item = updater.incremental_metadata(release, '0.8.0')
        self.assertEqual(item['version'], '0.8.1')
        self.assertEqual(item['base_version'], '0.8.0')
        self.assertIsNone(
            updater.incremental_metadata(release, '0.7.0'))
        self.assertIsNone(
            updater.incremental_metadata({'version': '0.8.1'}, '0.8.0'))

    def test_download_incremental_verifies_hash_and_url(self):
        content = b'patch payload'
        release = {
            'version': '0.8.1',
            'incremental': {
                'base_version': '0.8.0',
                'download_url': '/test/product/patch',
                'file_size': len(content),
                'sha256': sha256(content).hexdigest(),
            },
        }
        session = FakeSession(FakeResponse(content))
        with tempfile.TemporaryDirectory() as temp:
            target = updater.download_incremental(
                'https://gateway.test', 'token', release, '0.8.0',
                temp, session=session)
            self.assertEqual(target.read_bytes(), content)
            self.assertEqual(
                target.name,
                'LOMVoiceCloud-Patch-0.8.0-to-0.8.1.zip')
            self.assertEqual(
                session.request[0],
                'https://gateway.test/test/product/patch')
            self.assertFalse(session.request[1]['allow_redirects'])

    @mock.patch('updater.subprocess.Popen')
    def test_launch_update_passes_expected_arguments(self, popen):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'app').mkdir()
            installer = root / 'LOMVoiceCloud-Setup-0.1.1.exe'
            installer.write_bytes(b'exe')
            result = updater.launch_update(
                installer, root, os.getpid())
            self.assertIs(result, popen.return_value)
            args = popen.call_args.args[0]
            self.assertEqual(args[0], str(installer.resolve()))
            self.assertEqual(args[1], '--update')
            self.assertEqual(args[2], '/D=%s' % root.resolve())
            self.assertEqual(args[3], '--pid=%d' % os.getpid())

    def test_launch_update_rechecks_downloaded_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'app').mkdir()
            installer = root / 'LOMVoiceCloud-Setup-0.1.5.exe'
            installer.write_bytes(b'exe')
            with self.assertRaisesRegex(
                    updater.UpdateError, 'SHA256'):
                updater.launch_update(
                    installer, root, os.getpid(),
                    expected_sha256='0' * 64,
                    expected_size=3)

    @mock.patch('updater.subprocess.Popen')
    def test_launch_incremental_copies_helper_and_calls_apply(self, popen):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'app').mkdir()
            patch = root / 'LOMVoiceCloud-Patch-0.8.0-to-0.8.1.zip'
            patch.write_bytes(b'patch')
            result = updater.launch_incremental_update(
                patch, root, os.getpid(), '0.8.0', '0.8.1')
            self.assertIs(result, popen.return_value)
            helper = root / 'apply-incremental-0.8.1.py'
            self.assertTrue(helper.is_file())
            args = popen.call_args.args[0]
            self.assertEqual(args[0], sys.executable)
            self.assertEqual(Path(args[1]).resolve(), helper.resolve())
            self.assertIn('--patch', args)
            patch_arg = args[args.index('--patch') + 1]
            self.assertEqual(Path(patch_arg).resolve(), patch.resolve())
            self.assertIn('--base-version', args)

    def test_cleanup_old_installers_keeps_newest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for index in range(4):
                prefix = 'HuoxiaPeiyin' if index < 2 else 'LOMVoiceCloud'
                path = root / (
                    '%s-Setup-0.1.%d.exe' % (prefix, index))
                path.write_bytes(b'exe')
                os.utime(path, (1000 + index, 1000 + index))
            partials = [
                root / 'HuoxiaPeiyin-Setup-0.1.8.exe.part',
                root / 'LOMVoiceCloud-Setup-0.1.9.exe.part',
            ]
            for partial in partials:
                partial.write_bytes(b'part')
            updater.cleanup_old_installers(root, keep=2)
            names = sorted(path.name for path in root.glob('*.exe'))
            self.assertEqual(names, [
                'LOMVoiceCloud-Setup-0.1.2.exe',
                'LOMVoiceCloud-Setup-0.1.3.exe',
            ])
            self.assertTrue(all(not path.exists() for path in partials))


if __name__ == '__main__':
    unittest.main()
