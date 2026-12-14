# -*- coding: utf-8 -*-
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent


class ProductNamingTests(unittest.TestCase):
    def test_new_public_names_and_compatible_internal_paths(self):
        launcher = (
            ROOT / 'launcher' / 'LOMVoiceCloud.Launcher.cs'
        ).read_text(encoding='utf-8')
        installer = (
            ROOT / 'installer' / 'LOMVoiceCloud.Setup.cs'
        ).read_text(encoding='utf-8')

        self.assertIn('namespace LOMVoiceCloudLauncher', launcher)
        self.assertIn('namespace LOMVoiceCloudSetup', installer)
        self.assertIn('LauncherName = "LOMVoiceCloud.exe"', installer)
        self.assertIn('LegacyLauncherName = "启动器.exe"', installer)
        self.assertIn('Uninstall\\HuoxiaPeiyin', installer)
        self.assertIn(
            'private const string ProductName = "LOMVoiceCloud";',
            installer)
        self.assertFalse(
            (ROOT / 'launcher' / 'HuoxiaPeiyin.Launcher.cs').exists())
        self.assertFalse(
            (ROOT / 'installer' / 'HuoxiaPeiyin.Setup.cs').exists())


if __name__ == '__main__':
    unittest.main()
