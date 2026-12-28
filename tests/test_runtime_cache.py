# -*- coding: utf-8 -*-
import sys
from pathlib import Path
import threading
import unittest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'engine'))

import runtime_cache


class RuntimeCacheTests(unittest.TestCase):
    def test_bounded_lru_evicts_oldest_and_touches_reads(self):
        cache = runtime_cache.BoundedLRU(2)
        cache.set('a', 1)
        cache.set('b', 2)
        self.assertEqual(cache.get('a'), 1)
        cache.set('c', 3)
        self.assertIsNone(cache.get('b'))
        self.assertEqual(cache.get('a'), 1)
        self.assertEqual(cache.get('c'), 3)
        self.assertEqual(len(cache), 2)

    def test_completed_claims_are_pruned_after_ttl(self):
        claims = {
            'old': {
                'event': threading.Event(),
                'finished_at': 100.0,
            },
            'new': {
                'event': threading.Event(),
                'finished_at': 195.0,
            },
            'running': {
                'event': threading.Event(),
                'finished_at': 0.0,
            },
        }
        claims['old']['event'].set()
        claims['new']['event'].set()
        removed = runtime_cache.prune_completed_claims(
            claims, threading.Lock(), ttl=30.0, now=200.0)
        self.assertEqual(removed, 1)
        self.assertNotIn('old', claims)
        self.assertIn('new', claims)
        self.assertIn('running', claims)

    def test_wait_for_claim_distinguishes_ready_retry_and_timeout(self):
        ready = {'event': threading.Event(), 'result': b'audio', 'error': None}
        ready['event'].set()
        canceled = {
            'event': threading.Event(),
            'result': None,
            'error': RuntimeError('prefetch cancelled'),
        }
        canceled['event'].set()
        self.assertEqual(
            runtime_cache.wait_for_claim_result(ready), 'ready')
        self.assertEqual(
            runtime_cache.wait_for_claim_result(canceled), 'retry')
        self.assertEqual(
            runtime_cache.wait_for_claim_result({}, timeout=0.01), 'retry')


if __name__ == '__main__':
    unittest.main()
