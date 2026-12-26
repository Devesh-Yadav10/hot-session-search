"""An empty answer must say whether it means "not there" or "cannot tell"."""
import json
import os
import sqlite3
import unittest

from helpers import HotmemTest


class FreshnessTest(HotmemTest):
    def make_old(self, hours):
        con = sqlite3.connect(str(self.db))
        con.execute("UPDATE meta SET value = CAST(value AS REAL) - ? WHERE key='last_ingest'", (hours * 3600,))
        con.commit()
        con.close()

    def hook(self, prompt='please look at the quokka deploy', sid='new'):
        out = self.run_cli('hook', stdin=json.dumps({'prompt': prompt, 'session_id': sid}))
        return json.loads(out)['hookSpecificOutput']['additionalContext'] if out.strip() else ''

    def test_exit_codes(self):
        self.assertIn('no index', self.run_cli('search', 'quokka', rc=3))
        self.assertFalse(self.db.exists())                      # a search must not create an empty index
        self.run_cli('stats', rc=3)
        self.session('s', ('user', 'quokka deploy notes'))
        self.run_cli('ingest')
        self.run_cli('search', 'quokka', rc=0)
        self.assertNotIn('cannot prove', self.run_cli('search', 'wombat', rc=1))
        self.run_cli('search', 'of', rc=2)
        self.run_cli('serach', rc=2)

    def test_stale_index(self):
        self.session('s', ('user', 'quokka deploy notes'))
        self.run_cli('ingest')
        self.make_old(5)
        self.assertIn('STALE: last finished ingest was 5 h ago', self.run_cli('search', 'wombat', rc=4))
        self.assertIn('STALE', self.run_cli('search', 'quokka', rc=0))      # a hit is still a hit, with a warning
        self.env['HOTMEM_STALE_HOURS'] = '6'
        self.run_cli('search', 'wombat', rc=1)

    def test_index_with_a_shorter_window(self):
        self.session('s', ('user', 'quokka deploy notes'))
        self.env['HOTMEM_DAYS'] = '2'
        self.run_cli('ingest')
        self.env['HOTMEM_DAYS'] = '14'
        self.assertIn('index covers 2 days, you asked for 14', self.run_cli('search', 'wombat', rc=4))

    def test_broken_index_file(self):
        self.db.parent.mkdir()
        self.db.write_bytes(b'this is not a database' * 100)
        self.assertIn('index not readable', self.run_cli('search', 'quokka', rc=3))

    def test_empty_index_proves_nothing(self):
        self.run_cli('ingest')
        self.assertIn('no session files', self.run_cli('search', 'quokka', rc=4))

    def test_crashes_do_not_look_like_nothing_found(self):
        self.session('s', ('user', 'quokka deploy notes'))
        self.run_cli('ingest')
        self.env['HOTMEM_DAYS'] = 'two'                         # a typo falls back to the default
        self.assertIn('quokka', self.run_cli('search', 'quokka', rc=0))
        self.assertIn('quokka', self.hook())
        self.run_cli('search', 'quokka', rc=3, code='import sys, hotmem\ndef no(*a, **k): raise PermissionError(13, "denied")\n'
                     'hotmem.connect = no\nsys.exit(hotmem.main(["hotmem.py"] + sys.argv[1:]))')

    def test_hook_says_once_that_it_cannot_search_and_recovers(self):
        self.assertIn('does NOT mean the topic is new', self.hook())
        self.assertEqual(self.hook(), '')                       # no nagging
        self.session('s', ('user', 'quokka deploy notes'))
        self.run_cli('ingest')
        self.assertIn('quokka', self.hook())                    # the failed attempt did not use up the one search
        self.assertEqual(self.hook(), '')

    @unittest.skipUnless(os.name == 'posix', 'POSIX permission semantics only')
    def test_hook_that_runs_before_the_first_ingest_keeps_the_folder_private(self):
        del self.env['HOTMEM_DB']
        self.hook()
        self.assertEqual((self.home / '.hotmem').stat().st_mode & 0o077, 0)

    def test_hook_does_not_return_the_current_session(self):
        self.session('current', ('user', 'please look at the quokka deploy'))
        self.run_cli('ingest')
        self.assertEqual(self.hook(sid='current'), '')
        self.assertIn('quokka', self.hook(sid='other'))

    def test_offline_folder_is_named_and_its_sessions_are_kept(self):
        self.session('s', ('user', 'quokka deploy notes'))
        self.run_cli('ingest')
        os.rename(str(self.sessions), str(self.home / 'unplugged'))
        self.assertIn('folder not found', self.run_cli('ingest'))
        self.assertIn('folder not found', self.run_cli('search', 'quokka', rc=0))
        self.assertIn('cannot prove absence', self.run_cli('search', 'wombat', rc=4))


if __name__ == '__main__':
    unittest.main()
