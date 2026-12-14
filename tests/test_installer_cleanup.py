# -*- coding: utf-8 -*-
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent


class InstallerCleanupTests(unittest.TestCase):
    def test_uninstaller_uses_delayed_retry_outside_install_directory(self):
        source = (
            ROOT / 'installer' / 'HuoxiaPeiyin.Setup.cs'
        ).read_text(encoding='utf-8')

        self.assertIn('ScheduleSelfDelete(targetDir);', source)
        self.assertNotIn('timeout /t 2 /nobreak', source)
        helper = source.split(
            'private static void ScheduleSelfDelete', 1
        )[1].split('private static bool CleanupGameRuntime', 1)[0]
        self.assertIn('Start-Sleep -Milliseconds 1200', helper)
        self.assertIn(
            'for ($attempt = 0; $attempt -lt 40; $attempt++)', helper)
        self.assertIn(
            'Remove-Item -LiteralPath $target -Recurse -Force', helper)
        self.assertIn('WorkingDirectory = parent', helper)
        self.assertIn('Encoding.Unicode.GetBytes(script)', helper)


if __name__ == '__main__':
    unittest.main()
