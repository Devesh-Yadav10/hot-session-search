"""A killed, slow or partly failing ingest must not leave an index that looks complete."""
import json
import os
import socket
import subprocess
import sys
import time
import unittest

from helpers import HotmemTest

# Runs ingest and dies without any cleanup, like kill -9 or a power cut, when it opens file number argv[1].
DIE = '''
import os, sys, hotmem
hotmem.BATCH_FILES = 1
real, n = hotmem.parse_file, []
def parse(path):
    n.append(path)
    if len(n) == int(sys.argv[1]):
        os._exit(9)
    return real(path)
hotmem.parse_file = parse
hotmem.ingest()
'''


class IngestSafetyTest(HotmemTest):
    def make(self, count):
        for i in range(count):
            path = self.session('s%d' % i, ('user', 'quokka note %d' % i))
            os.utime(str(path), (time.time() - i * 60, time.time() - i * 60))          # s0 is the newest

    def lock(self):
        return self.db.with_name('hotmem.db.lock')

    def forget_owner(self):
        if os.name != 'posix':                       # only POSIX can see that the owner died; elsewhere wait it out
            os.utime(str(self.lock()), (1, 1))

    def test_killed_run_keeps_its_work_and_is_reported_as_incomplete(self):
        self.make(5)
        self.run_cli('3', code=DIE, rc=9)
        self.assertTrue(self.lock().exists())
        self.forget_owner()
        out = self.run_cli('search', 'wombat', rc=4)
        self.assertIn('INCOMPLETE: ingest was interrupted, 2 of 5 changed files read', out)
        self.assertIn('s0.jsonl', self.run_cli('search', 'quokka'))                    # newest files come first
        self.assertIn('5 files in window, 3 re-indexed', self.run_cli('ingest'))       # and the rest continue
        self.run_cli('search', 'wombat', rc=1)

    def test_run_killed_before_its_first_commit_is_reported_too(self):
        self.make(1)
        self.run_cli('ingest')
        self.session('later', ('user', 'wombat note'))
        self.run_cli('1', code=DIE, rc=9)
        self.forget_owner()
        self.assertIn('0 of 1 changed files read', self.run_cli('search', 'wombat', rc=4))

    def test_budget_stops_cleanly_and_always_makes_progress(self):
        self.make(3)
        self.assertIn('1 of 3 changed files', self.run_cli('ingest', '--budget', '0', rc=4))
        self.run_cli('search', 'wombat', rc=4)
        self.run_cli('ingest', '--budget', '0', rc=4)
        self.run_cli('ingest', '--budget', '0', rc=0)
        self.run_cli('search', 'wombat', rc=1)
        self.run_cli('ingest', '--budget', 'soon', rc=2)

    def test_live_lock_is_respected_and_dead_one_is_not(self):
        self.make(1)
        self.db.parent.mkdir()
        owner = {'pid': os.getpid(), 'host': socket.gethostname(), 'id': 'x'}
        self.lock().write_text(json.dumps(owner), encoding='utf-8')
        self.assertIn('another ingest is running', self.run_cli('ingest'))
        self.assertTrue(self.lock().exists())
        gone = subprocess.Popen([sys.executable, '-c', ''])
        gone.wait()
        self.lock().write_text(json.dumps(dict(owner, pid=gone.pid)), encoding='utf-8')
        self.forget_owner()
        self.assertIn('1 re-indexed', self.run_cli('ingest'))
        self.assertFalse(self.lock().exists())

    def test_one_broken_file_does_not_stop_the_others(self):
        self.make(2)
        bad = {'type': 'response_item', 'payload': {'type': 'message', 'role': ['not', 'text'], 'content': 'x y z'}}
        (self.sessions / 'bad.jsonl').write_text(json.dumps(bad) + '\n', encoding='utf-8')
        self.assertIn('could not read 1 files', self.run_cli('ingest'))
        self.assertIn('s1.jsonl', self.run_cli('search', 'quokka'))
        self.assertIn('could not be read', self.run_cli('search', 'wombat', rc=4))

    def test_broken_json_chat_is_reported_not_indexed_as_empty(self):
        """Half a file from an interrupted write used to count as a session without messages."""
        self.make(1)
        (self.sessions / 'chat.json').write_text('{"messages": [{"role": "user", "content": "womb', encoding='utf-8')
        self.assertIn('could not read 1 files', self.run_cli('ingest'))
        self.run_cli('search', 'wombat', rc=4)
        (self.sessions / 'chat.json').write_text('{"messages": {}}', encoding='utf-8')
        self.assertIn('could not read 1 files', self.run_cli('ingest'))
        whole = {'messages': [{'role': 'user', 'content': 'wombat note'}]}
        (self.sessions / 'chat.json').write_text(json.dumps(whole), encoding='utf-8')
        self.run_cli('ingest')
        self.assertIn('chat.json', self.run_cli('search', 'wombat'))

    def raw(self, name, data):
        (self.sessions / name).write_bytes(data)

    def test_odd_values_do_not_stop_ingest_or_lose_the_message(self):
        self.make(1)
        cut_emoji = {'type': 'user', 'sessionId': 'e', 'message': {'role': 'user', 'content': 'wombat \ud83d note'}}
        odd_fields = {'type': 'user', 'sessionId': ['o'], 'timestamp': {'at': 1},
                      'message': {'role': 'user', 'content': 'numbat note'}}
        self.raw('emoji.jsonl', json.dumps(cut_emoji).encode())        # half of an emoji, left by a truncated output
        self.raw('odd.jsonl', b'{"type": "session_meta", "payload": [1]}\n' + json.dumps(odd_fields).encode())
        self.raw('deep.jsonl', b'{"a":' + b'[' * 100000 + b'\n' + json.dumps(dict(odd_fields, sessionId='d')).encode())
        self.assertNotIn('could not read', self.run_cli('ingest'))
        self.assertIn('emoji.jsonl', self.run_cli('search', 'wombat'))
        out = self.run_cli('search', 'numbat')
        self.assertIn('odd.jsonl', out)
        self.assertIn('deep.jsonl', out)

    def test_byte_order_mark_and_upper_case_extension(self):
        line = {'type': 'user', 'sessionId': 'b', 'message': {'role': 'user', 'content': 'wombat note'}}
        self.raw('bom.jsonl', b'\xef\xbb\xbf' + json.dumps(line).encode() + b'\r\n')
        self.raw('chat.json', b'\xef\xbb\xbf' + json.dumps({'sessionId': 'c', 'messages': [line['message']]}).encode())
        self.raw('UPPER.JSONL', json.dumps(dict(line, sessionId='u')).encode())
        self.run_cli('ingest')
        out = self.run_cli('search', 'wombat')
        for name in ('bom.jsonl', 'chat.json', 'UPPER.JSONL'):
            self.assertIn(name, out)


if __name__ == '__main__':
    unittest.main()
