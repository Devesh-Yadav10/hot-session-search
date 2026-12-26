"""Shared fixture: a temporary home, a sessions folder and a private index. All session text is invented."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HOTMEM = Path(__file__).resolve().parent.parent / 'hotmem.py'


def stamp(age_hours=0.0):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - age_hours * 3600))


class HotmemTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.sessions = self.home / 'sessions'
        self.sessions.mkdir()
        self.db = self.home / 'db' / 'hotmem.db'
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('HOTMEM_')}
        self.env.update(HOTMEM_DB=str(self.db), HOTMEM_ROOTS=str(self.sessions),
                        HOME=str(self.home), USERPROFILE=str(self.home))

    def session(self, name, *messages, folder=None, first=None, age_hours=0.0):
        """Write one session. messages are (role, text); first adds fields to the opening line, e.g. entrypoint."""
        lines = []
        for i, (role, text) in enumerate(messages):
            line = {'type': role, 'sessionId': name, 'timestamp': stamp(age_hours),
                    'message': {'role': role, 'content': text}}
            if i == 0:
                line.update(first or {})
            lines.append(json.dumps(line))
        path = (folder or self.sessions) / (name + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def run_cli(self, *args, rc=0, stdin=None, code=None):
        """Run hotmem.py, or `code` with hotmem importable, and check the exit code."""
        head = [sys.executable, '-c', code] if code else [sys.executable, str(HOTMEM)]
        env = dict(self.env, PYTHONPATH=str(HOTMEM.parent))
        p = subprocess.run(head + list(args), env=env, input=stdin, capture_output=True, text=True,
                           encoding='utf-8', timeout=60)
        self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
        return p.stdout
