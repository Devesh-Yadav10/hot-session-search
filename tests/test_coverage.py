"""coverage compares the disk with the index and names every hole."""
import json
import os
import sqlite3
import time
import unittest

from helpers import HotmemTest


class CoverageTest(HotmemTest):
    def report(self, *args, rc=0):
        r = json.loads(self.run_cli('coverage', '--json', *args, rc=rc))
        return r, {row['agent']: row for row in r['rows']}

    def test_everything_indexed(self):
        self.session('a', ('user', 'quokka one'), folder=self.home / '.claude' / 'projects' / 'demo')
        self.session('b', ('user', 'quokka two'))
        self.run_cli('coverage', rc=3)
        self.run_cli('ingest')
        r, rows = self.report()
        self.assertEqual(r['verdict'], 'COVERED')
        self.assertEqual((rows['claude']['on_disk'], rows['claude']['indexed']), (1, 1))
        self.assertEqual(rows['codex']['status'], 'no folder')

    def test_file_that_ingest_should_have_read_is_missing(self):
        path = self.session('a', ('user', 'quokka one'))
        self.session('b', ('user', 'quokka two'))
        self.run_cli('ingest')
        con = sqlite3.connect(str(self.db))
        con.execute('DELETE FROM files WHERE path = ?', (str(path),))
        con.commit()
        con.close()
        os.utime(str(path), (time.time() - 600, time.time() - 600))
        r, rows = self.report(rc=1)
        self.assertEqual((r['verdict'], rows['extra']['missing'], rows['extra']['indexed']), ('GAPS', 1, 1))

    def test_newer_file_is_pending_not_missing(self):
        self.session('a', ('user', 'quokka one'))
        self.run_cli('ingest')
        path = self.session('b', ('user', 'quokka two'))
        os.utime(str(path), (time.time() + 5, time.time() + 5))
        _, rows = self.report()
        self.assertEqual((rows['extra']['pending'], rows['extra']['missing']), (1, 0))

    def test_agent_that_is_not_indexed(self):
        self.session('a', ('user', 'quokka one'))
        chats = self.home / '.cursor' / 'chats' / 'x'
        chats.mkdir(parents=True)
        (chats / 'store.db').write_bytes(b'')
        self.run_cli('ingest')
        _, rows = self.report(rc=1)
        self.assertEqual(rows['cursor']['status'], 'NOT INDEXED (sqlite)')
        self.report('--ignore', 'cursor', rc=0)

    def test_compressed_and_not_understood_files(self):
        codex = self.home / '.codex' / 'sessions'
        codex.mkdir(parents=True)
        (codex / 'rollout-1.jsonl.zst').write_bytes(b'x')
        (self.sessions / 'odd.jsonl').write_text('{"who": "me", "said": "quokka"}\n', encoding='utf-8')
        self.run_cli('ingest')
        _, rows = self.report(rc=1)
        self.assertEqual((rows['codex']['unread'], rows['codex']['status']), (1, 'GAP'))
        self.assertEqual(rows['extra']['status'], 'NO TEXT')

    def test_offline_folder_and_nothing_to_judge(self):
        self.run_cli('ingest')
        self.assertEqual(self.report(rc=4)[0]['verdict'], 'CANNOT JUDGE')
        self.session('a', ('user', 'quokka one'))
        self.env['HOTMEM_ROOTS'] += os.pathsep + str(self.home / 'unplugged')
        self.run_cli('ingest')
        r, _ = self.report(rc=1)
        self.assertIn('OFFLINE', [row['status'] for row in r['rows']])


if __name__ == '__main__':
    unittest.main()
