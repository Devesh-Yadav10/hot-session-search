"""Exact topic first, automated runs below people, repeats of one job folded."""
import json
import unittest

import hotmem
from helpers import HotmemTest


class RankingTest(HotmemTest):
    def order(self, *args):
        lines = [ln for ln in self.run_cli('search', *args).splitlines() if ln.startswith('- ')]
        return [ln.rsplit('| ', 1)[1].replace('\\', '/').rsplit('/', 1)[1][:-6] for ln in lines], lines

    def test_message_with_all_words_beats_a_message_repeating_one(self):
        self.session('noisy', ('user', 'quokka quokka quokka quokka'))
        self.session('exact', ('user', 'we should talk about how to rotate the backup of the billing service, and the '
                               'schedule for the quokka job is part of that ' + 'plus other unrelated words ' * 12))
        for i in range(6):
            self.session('fill%d' % i, ('user', 'rotate the backup of the other service'))
        self.run_cli('ingest')
        names, lines = self.order('quokka backup rotate')
        self.assertEqual(names[0], 'exact', lines)
        self.assertIn('3/3 words', lines[0])

    def test_automated_runs_are_below_people_and_folded(self):
        for day in range(1, 6):
            self.session('job%d' % day, ('user', 'Nightly quokka report 2026-12-0%d' % day),
                         first={'entrypoint': 'sdk-cli', 'turnOrigin': 'sdk'})
        self.session('person', ('user', 'where did we put the quokka report, it was in some folder I forgot about'))
        self.run_cli('ingest')
        names, lines = self.order('quokka report')
        self.assertEqual(len(names), 2, lines)
        self.assertEqual(names[0], 'person')
        self.assertIn('auto', lines[1])
        self.assertIn('(+4 similar runs)', lines[1])
        names, _ = self.order('--all', 'quokka report')
        self.assertEqual(len(names), 6)
        self.assertNotEqual(names[0], 'person')

    def auto(self, *messages, **first):
        return hotmem.parse_file(self.session('x', *messages, first=first))['auto']

    def test_what_counts_as_automated(self):
        go = ('user', 'fix the quokka test')
        self.assertFalse(self.auto(go))
        self.assertFalse(self.auto(go, entrypoint='cli', promptSource='typed'))
        self.assertTrue(self.auto(go, entrypoint='sdk-cli'))
        self.assertTrue(self.auto(go, turnOrigin='scheduled'))
        self.assertTrue(self.auto(('user', '<scheduled-task name="digest">collect the news</scheduled-task>')))
        self.assertTrue(self.auto(('user', 'You are a subagent. Read the quokka module')))
        self.assertFalse(self.auto(('user', 'You are a poet. Write about a quokka')))
        # a person who replies inside an automated run turns it into a normal session
        self.assertFalse(self.auto(('user', 'You are a subagent. Read the module'), ('user', 'stop, use the other one')))

    def test_headless_codex_run_and_forked_session_id(self):
        path = self.sessions / 'rollout.jsonl'
        lines = [{'type': 'session_meta', 'payload': {'id': 'child', 'originator': 'codex_exec'}},
                 {'type': 'session_meta', 'payload': {'id': 'parent', 'originator': 'cli'}},
                 {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': 'quokka job'}}]
        path.write_text('\n'.join(map(json.dumps, lines)), encoding='utf-8')
        got = hotmem.parse_file(path)
        self.assertEqual((got['session'], got['auto']), ('child', True))

    def test_text_after_an_injected_block_is_indexed(self):
        self.session('s', ('user', '<system-reminder>be nice</system-reminder>\nfind the quokka invoice'))
        self.run_cli('ingest')
        out = self.run_cli('search', 'quokka')
        self.assertIn('find the quokka invoice', out)
        self.assertNotIn('be nice', out)


if __name__ == '__main__':
    unittest.main()
