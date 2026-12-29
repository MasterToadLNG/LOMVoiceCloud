# -*- coding: utf-8 -*-
import os
from pathlib import Path
import tempfile
import unittest

from desktop import game_path


class GamePathTests(unittest.TestCase):
    def test_ascii_and_non_ascii_paths(self):
        self.assertTrue(game_path.is_ascii_path(r'D:\LegendOfMortal'))
        self.assertEqual(game_path.path_error(r'D:\LegendOfMortal'), '')
        self.assertFalse(game_path.is_ascii_path(
            r'D:\活侠传\LegendOfMortal'))
        self.assertIn(
            '纯英文路径',
            game_path.path_error(r'D:\活侠传\LegendOfMortal'))

    def test_resolved_path_is_checked(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / '游戏'
            folder.mkdir()
            self.assertFalse(game_path.is_ascii_path(folder))
            self.assertIn('纯英文路径', game_path.path_error(folder))


if __name__ == '__main__':
    unittest.main()
