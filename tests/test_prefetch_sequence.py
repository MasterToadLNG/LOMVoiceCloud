# -*- coding: utf-8 -*-
import sys
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))

import prefetch_sequence


class PrefetchSequenceTests(unittest.TestCase):
    def test_server_candidates_are_indexed_and_invalid_rows_ignored(self):
        plan = {
            'available': True,
            'candidates': [
                {'index': 4, 'speaker': '甲', 'text': '四'},
                {'index': 'bad', 'speaker': '乙', 'text': '坏'},
                {'text': '缺索引'},
            ],
        }
        result = prefetch_sequence.server_prefetch_candidates(plan)
        self.assertEqual(list(result), [4])
        self.assertIsNone(
            prefetch_sequence.server_prefetch_candidates({}))

    def test_merge_keeps_local_rows_and_sorts_indices(self):
        rows = [(5, '甲', '五')]
        merged = prefetch_sequence.merge_prefetch_sequence_rows(
            rows, {3: {'speaker': '乙', 'text': '三'}})
        self.assertEqual(
            merged, [(3, '乙', '三'), (5, '甲', '五')])

    def test_branch_budget_allows_without_budget_and_blocks_overspend(self):
        self.assertTrue(
            prefetch_sequence.branch_budget_allows(100, 50, 0))
        self.assertTrue(
            prefetch_sequence.branch_budget_allows(10, 20, 30))
        self.assertFalse(
            prefetch_sequence.branch_budget_allows(25, 10, 30))

    def test_transition_action_clears_only_scene_change_or_rewind(self):
        self.assertEqual(
            prefetch_sequence.prefetch_transition_action(
                False, False, True), 'prune')
        self.assertEqual(
            prefetch_sequence.prefetch_transition_action(
                True, False, False), 'clear')
        self.assertEqual(
            prefetch_sequence.prefetch_transition_action(
                False, True, False), 'clear')


if __name__ == '__main__':
    unittest.main()
