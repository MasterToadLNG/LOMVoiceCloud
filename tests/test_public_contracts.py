# -*- coding: utf-8 -*-
"""Neutral fixtures for client modules that are safe to run publicly."""
import sys
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))

import cache_resolver
import prefetch_policy
import project_info
import text_normalizer


class PublicContractTests(unittest.TestCase):
    def test_traditional_text_normalizes_for_lookup(self):
        self.assertEqual(
            text_normalizer.lookup_text('繁體字與簡體字'),
            '繁体字与简体字')

    def test_traditional_and_simplified_share_cache_key(self):
        simplified = cache_resolver.make_key(
            'art:role', 'voice_example', '你好吗', '', 'generation')
        traditional = cache_resolver.make_key(
            'art:role', 'voice_example', '你好嗎', '', 'generation')
        self.assertEqual(simplified, traditional)

    def test_prefetch_window_is_ordered_and_bounded(self):
        lines = [
            (10, 'role', '短句。'),
            (11, 'role', '短句。'),
            (12, 'role', '短句。'),
            (13, 'role', '短句。'),
            (14, 'role', '短句。'),
        ]
        window = prefetch_policy.window_indices(
            lines, 10, min_lines=3, max_lines=4,
            target_seconds=20)
        self.assertEqual(window, [11, 12, 13, 14])

    def test_project_info_rejects_script_links(self):
        result = project_info.normalize_project_info({
            'sections': [
                {'type': 'link', 'text': 'safe',
                 'url': 'https://example.com'},
                {'type': 'link', 'text': 'unsafe',
                 'url': 'javascript:alert(1)'},
                {'type': 'html', 'text': '<script>bad()</script>'},
            ],
        })
        self.assertEqual(len(result['sections']), 1)
        self.assertEqual(
            result['sections'][0]['url'], 'https://example.com')


if __name__ == '__main__':
    unittest.main()
