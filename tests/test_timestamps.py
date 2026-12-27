"""Timestamp offsets must not be mistaken for local wall-clock time."""
import datetime
import os
import subprocess
import sys
import unittest

import hotmem


class TimestampTest(unittest.TestCase):
    def test_equivalent_offsets(self):
        code = '''
import hotmem
import time
if hasattr(time, 'tzset'):
    time.tzset()
expected = hotmem._ts_epoch('2026-12-26T10:00:00Z')
assert expected == 1798279200, expected
assert hotmem._ts_epoch('2026-12-26T10:00:00+00:00') == expected
assert hotmem._ts_epoch('2026-12-26T19:00:00+09:00') == expected
assert hotmem._ts_epoch('2026-12-26T02:00:00-08:00') == expected
'''
        subprocess.run([sys.executable, '-c', code], cwd=os.path.dirname(hotmem.__file__),
                       env=dict(os.environ, TZ='America/Los_Angeles'), check=True)

    def test_naive_timestamp_remains_local(self):
        self.assertEqual(hotmem._ts_epoch('2026-12-26T10:00:00'),
                         datetime.datetime(2026, 12, 26, 10).timestamp())

    def test_invalid_timestamp(self):
        self.assertIsNone(hotmem._ts_epoch('not a timestamp'))
        self.assertIsNone(hotmem._ts_epoch('2026-12-26'))
