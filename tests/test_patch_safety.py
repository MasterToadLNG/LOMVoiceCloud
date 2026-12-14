# -*- coding: utf-8 -*-
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))

import apply_incremental_update


class PatchSafetyTests(unittest.TestCase):
    def test_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            patch = root / 'bad.zip'
            with zipfile.ZipFile(patch, 'w') as archive:
                archive.writestr('../outside.txt', 'bad')
            with self.assertRaisesRegex(
                    apply_incremental_update.PatchError, '不安全路径'):
                apply_incremental_update.extract_patch(
                    patch, root / 'stage')

    def test_rejects_excessive_uncompressed_size(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            patch = root / 'large.zip'
            with zipfile.ZipFile(patch, 'w') as archive:
                archive.writestr('app/large.bin', b'0123456789')
            with mock.patch.object(
                    apply_incremental_update,
                    'MAX_PATCH_FILE_BYTES', 8):
                with self.assertRaisesRegex(
                        apply_incremental_update.PatchError, '单文件过大'):
                    apply_incremental_update.extract_patch(
                        patch, root / 'stage')

    def test_rejects_excessive_file_count(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            patch = root / 'many.zip'
            with zipfile.ZipFile(patch, 'w') as archive:
                for index in range(3):
                    archive.writestr('app/%d.txt' % index, b'x')
            with mock.patch.object(
                    apply_incremental_update, 'MAX_PATCH_FILES', 2):
                with self.assertRaisesRegex(
                        apply_incremental_update.PatchError, '数量超过'):
                    apply_incremental_update.extract_patch(
                        patch, root / 'stage')


if __name__ == '__main__':
    unittest.main()
