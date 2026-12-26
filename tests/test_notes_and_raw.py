"""HOTMEM_NOTES and HOTMEM_RAW: labelled, off by default, and loud about files that could not be read."""
import json
import os
import subprocess
import sys
import time
import unicodedata
import unittest

from helpers import HOTMEM, HotmemTest


class NotesAndRawTest(HotmemTest):
    def setUp(self):
        super().setUp()
        self.notes = self.home / 'projects' / 'shop' / 'memory'
        self.raw = self.home / 'exports'
        for folder in (self.notes, self.raw):
            folder.mkdir(parents=True)
        self.session('s', ('user', 'quokka invoice export'))

    def on(self):
        self.env['HOTMEM_NOTES'] = str(self.home / 'projects' / '*' / 'memory')
        self.env['HOTMEM_RAW'] = str(self.raw)

    def write(self, folder, name, text, age_days=0):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode('utf-8'))
        os.utime(str(path), (time.time() - age_days * 86400,) * 2)
        return path

    def line(self, out, name):
        return next((ln for ln in out.splitlines() if name in ln), '')

    def test_off_by_default(self):
        self.write(self.notes, 'n.md', 'quokka note')
        self.write(self.raw, 'r.md', 'quokka chat')
        self.assertIn('ok: 1 files', self.run_cli('ingest'))
        out = self.run_cli('search', 'quokka')
        self.assertNotIn('n.md', out)
        self.assertNotIn('r.md', out)

    def test_old_files_are_found_and_labelled(self):
        """Both kinds have no age limit: a note from last year is still a rule today."""
        self.on()
        self.write(self.notes, 'retries.md', '---\nname: Retry rule\n---\nquokka invoice: retry twice', age_days=300)
        self.write(self.raw, 'chat 2024-03-09.txt', 'me: which quokka invoice tool?', age_days=300)
        self.write(self.raw, 'plain.md', '# Call about paint\nquokka invoice')
        self.run_cli('ingest')
        self.run_cli('ingest')                                   # a second run must not age them out
        out = self.run_cli('search', 'quokka invoice')
        self.assertRegex(self.line(out, 'retries.md'), r'^- \[note · .*Retry rule')
        self.assertRegex(self.line(out, 'chat 2024'), r'^- \[raw · 2024-03-09 ')
        self.assertRegex(self.line(out, 'plain.md'), r'^- \[raw · undated .*Call about paint')
        self.assertLess(out.index('s.jsonl'), out.index('raw evidence (exported text'))
        self.assertLess(out.index('retries.md'), out.index('raw evidence (exported text'))
        self.assertLess(out.index('raw evidence (exported text'), out.index('plain.md'))

    def test_a_large_archive_does_not_push_sessions_out(self):
        self.on()
        for i in range(30):
            self.write(self.raw, 'r%d.md' % i, 'quokka invoice export')
        self.run_cli('ingest')
        out = self.run_cli('search', 'quokka invoice export')
        self.assertIn('s.jsonl', out)
        self.assertEqual(sum(ln.startswith('- [raw') for ln in out.splitlines()), 8)

    def test_copies_of_a_note_are_one_result_and_different_texts_are_two(self):
        self.on()
        for project, text in (('shop', 'wombat rule'), ('blog', 'wombat rule'), ('app', 'wombat rule, changed')):
            self.write(self.home / 'projects' / project / 'memory', 'rule.md', text)
        self.run_cli('ingest')
        self.assertEqual(self.run_cli('search', 'wombat').count('- [note'), 2)

    def test_end_of_a_long_transcript_and_the_file_name_are_searchable_and_secrets_masked(self):
        self.on()
        self.write(self.raw, 'boiler-manual.txt', 'filler word ' * 20000 + 'numbat password' + '=' + 'hunter22')
        self.run_cli('ingest')
        out = self.run_cli('search', 'numbat')
        self.assertIn('boiler-manual.txt', out)
        self.assertNotIn('hunter22', out)
        self.run_cli('search', 'hunter22', rc=1)                 # masked in the index, not only in the output
        self.assertIn('boiler-manual.txt', self.run_cli('search', 'boiler'))

    def test_files_that_are_not_text_are_named_as_unread(self):
        """An empty answer with such a file is 4, never 1."""
        self.on()
        self.write(self.raw, 'utf16.txt', 'wombat via utf-16'.encode('utf-16'))
        self.run_cli('ingest')
        self.assertIn('utf16.txt', self.run_cli('search', 'wombat'))
        for data in ('привет, это старая кодировка'.encode('cp1251'), b'ab\0\0cd'):
            self.write(self.raw, 'bad.txt', data)
            self.assertIn('could not read 1 files', self.run_cli('ingest'))
            self.assertIn('could not be read', self.run_cli('search', 'numbat', rc=4))

    @unittest.skipUnless(os.name == 'posix' and os.geteuid() != 0, 'needs POSIX permissions and no root')
    def test_locked_file_and_locked_project_are_loud(self):
        self.on()
        path = self.write(self.notes, 'n.md', 'wombat rule')
        self.run_cli('ingest')
        os.chmod(path, 0)
        self.write(self.notes, 'other.md', 'something')
        os.utime(str(path), (1, 1))
        out = self.run_cli('ingest')
        self.assertIn('could not read 1 files', out)
        self.assertIn(str(path), out)
        self.assertIn('the first is ' + str(path), self.run_cli('search', 'numbat', rc=4))
        os.chmod(path, 0o600)
        self.run_cli('ingest')
        project = self.notes.parent
        self.write(self.home / 'projects' / 'blog' / 'memory', 'b.md', 'a readable note')
        self.addCleanup(os.chmod, str(project), 0o700)
        os.chmod(project, 0)
        self.assertIn('HOTMEM_NOTES folder not found or not open to you', self.run_cli('ingest'))
        self.assertIn('n.md', self.run_cli('search', 'wombat'))         # kept, not dropped as deleted
        self.run_cli('search', 'numbat', rc=4)

    def test_offline_notes_are_kept_even_behind_a_pattern(self):
        self.on()
        self.write(self.notes, 'n.md', 'wombat rule', age_days=200)
        self.run_cli('ingest')
        os.rename(str(self.home / 'projects'), str(self.home / 'unplugged'))
        self.assertIn('HOTMEM_NOTES folder not found', self.run_cli('ingest'))
        self.assertIn('n.md', self.run_cli('search', 'wombat'))
        self.run_cli('search', 'numbat', rc=4)

    def test_a_setting_the_last_ingest_did_not_have(self):
        """A cron job without the variable would otherwise make every note search look like a proven "no"."""
        self.write(self.notes, 'n.md', 'wombat rule')
        self.run_cli('ingest')
        self.run_cli('search', 'wombat', rc=1)
        self.on()
        self.assertIn('not what the last ingest used', self.run_cli('search', 'wombat', rc=4))
        self.run_cli('ingest')
        self.run_cli('search', 'wombat')

    def test_undo(self):
        self.on()
        self.write(self.notes, 'n.md', 'wombat rule')
        self.run_cli('ingest')
        del self.env['HOTMEM_NOTES'], self.env['HOTMEM_RAW']
        self.run_cli('ingest')
        self.run_cli('search', 'wombat', rc=1)

    def test_coverage_counts_both_and_names_json_in_the_raw_folder(self):
        self.on()
        self.write(self.notes, 'n.md', 'wombat rule', age_days=100)
        self.write(self.notes, '.git/x.md', 'hidden')
        self.write(self.raw, 'r.txt', 'numbat')
        self.run_cli('ingest')
        rows = {r['agent']: r for r in json.loads(self.run_cli('coverage', '--json'))['rows']}
        self.assertEqual((rows['note']['on_disk'], rows['note']['indexed']), (1, 1))
        self.assertEqual((rows['raw']['on_disk'], rows['raw']['status']), (1, 'ok'))
        self.write(self.raw, 'conversations.json', '[]')
        self.assertIn('skipped 1 JSON files', self.run_cli('ingest'))
        rows = {r['agent']: r for r in json.loads(self.run_cli('coverage', '--json', rc=1))['rows']}
        self.assertEqual((rows['raw']['unread'], rows['raw']['status']), (1, 'GAP'))

    def test_empty_answer_with_skipped_json_is_no_proof(self):
        """The word may be in the JSON file that ingest skipped, so the answer is 4 until the file is converted."""
        self.on()
        path = self.write(self.raw, 'conversations.json', '[{"role": "user", "content": "wombat"}]')
        self.run_cli('ingest')
        self.assertIn('skipped 1 JSON files. Convert them to text', self.run_cli('search', 'wombat', rc=4))
        self.run_cli('search', 'quokka')
        os.rename(str(path), str(path.with_suffix('.txt')))
        self.run_cli('ingest')
        self.run_cli('search', 'wombat')
        self.run_cli('search', 'numbat', rc=1)                          # the stored skip is gone

    def test_unreadable_files_are_shown_with_a_reason(self):
        self.on()
        path = self.write(self.raw, 'bad.txt', b'ab\0\0cd')
        line = '%s (ValueError: not UTF-8 or UTF-16 text)' % path
        self.assertIn(line, self.run_cli('ingest'))
        self.assertIn(line, self.run_cli('search', 'numbat', rc=4))
        self.assertIn(line, self.run_cli('stats'))

    @unittest.skipUnless(os.name == 'posix' and os.geteuid() != 0, 'needs POSIX permissions and no root')
    def test_locked_file_and_folder_are_shown_with_a_reason(self):
        self.on()
        path = self.write(self.raw, 'locked.txt', 'wombat')
        folder = self.write(self.raw, 'closed/x.txt', 'wombat').parent
        self.addCleanup(os.chmod, str(folder), 0o700)
        os.chmod(path, 0)
        os.chmod(folder, 0)
        out = self.run_cli('ingest')
        for p in (path, folder):
            self.assertIn('%s (Permission denied)' % p, out)

    def hook(self, prompt):
        out = self.run_cli('hook', stdin=json.dumps({'prompt': prompt, 'session_id': prompt}))
        return json.loads(out)['hookSpecificOutput']['additionalContext'] if out.strip() else ''

    def test_hook_brings_notes_but_not_raw_evidence(self):
        self.on()
        self.write(self.notes, 'n.md', 'wombat rule')
        self.write(self.raw, 'r.md', 'wombat chat, numbat chat')
        self.run_cli('ingest')
        out = self.hook('tell me about the wombat')
        self.assertIn('n.md', out)
        self.assertNotIn('r.md', out)
        self.assertEqual(self.hook('tell me about the numbat'), '')

    def test_with_recent_a_note_is_shown_but_does_not_close_the_older_part(self):
        self.on()
        self.write(self.notes, 'n.md', 'wombat rule', age_days=100)
        self.write(self.raw, 'r.md', 'wombat chat')
        self.session('old', ('user', 'wombat plan'), age_hours=240)
        self.run_cli('ingest')
        out = self.run_cli('search', '--recent', '3', 'wombat')
        self.assertLess(out.index('n.md'), out.index('older sessions:'))
        self.assertIn('old.jsonl', out)
        self.session('new', ('user', 'wombat plan again'))
        self.run_cli('ingest')
        out = self.run_cli('search', '--recent', '3', 'wombat')
        self.assertIn('at least one word: older sessions: 1, raw files: 1. Add --deep', out)
        self.assertNotIn('r.md', out)

    def test_many_notes_leave_room_for_sessions(self):
        """Notes do not fade with age, so without a limit twelve short ones took all eight places."""
        self.on()
        for i in range(12):
            self.write(self.notes, 'n%d.md' % i, 'wombat %d' % i)
        self.session('new', ('user', 'wombat ' + 'other words ' * 200))
        self.run_cli('ingest')
        for option in ([], ['--recent', '3']):
            out = self.run_cli('search', *option, 'wombat')
            self.assertIn('new.jsonl', out)
            self.assertEqual(out.count('- [note'), 7)            # free places still go to notes

    def test_a_folder_moved_from_raw_to_notes_gets_the_other_label(self):
        """The files did not change, so ingest used to skip them and the old label stayed for good."""
        self.write(self.notes, 'n.md', 'wombat rule')
        self.env['HOTMEM_RAW'] = str(self.notes)
        self.run_cli('ingest')
        self.assertIn('- [raw', self.run_cli('search', 'wombat'))
        self.env['HOTMEM_NOTES'] = self.env.pop('HOTMEM_RAW')
        self.run_cli('ingest')
        self.assertIn('- [note', self.run_cli('search', 'wombat'))

    @unittest.skipUnless(os.name == 'posix' and os.geteuid() != 0, 'needs POSIX permissions and no root')
    def test_a_locked_folder_anywhere_in_a_pattern_is_named_and_kept(self):
        """glob skips it silently. While other folders matched, its notes were dropped as if deleted."""
        root = self.home / 'teams'
        self.write(root / 'a' / 'app' / 'memory', 'a.md', 'wombat rule')
        self.write(root / 'b' / 'app' / 'memory', 'b.md', 'numbat rule')
        self.addCleanup(os.chmod, str(root / 'a'), 0o700)
        for pattern, mode in (('*/app/memory', 0), ('*/*/memory', 0), ('*/*/memory', 0o400), ('*/*', 0o300)):
            with self.subTest(pattern=pattern, mode=mode):
                os.chmod(root / 'a', 0o700)
                self.env['HOTMEM_NOTES'] = str(root / pattern)
                self.run_cli('ingest')
                os.chmod(root / 'a', mode)
                self.assertIn('not open to you: ' + str(root / 'a'), self.run_cli('ingest'))
                self.assertIn('a.md', self.run_cli('search', 'wombat'))
                self.run_cli('search', 'zebra', rc=4)

    @unittest.skipUnless(os.name == 'posix', 'symbolic links need extra rights on Windows')
    def test_a_link_to_an_offline_drive_is_named_and_kept(self):
        self.on()
        self.write(self.notes, 'n.md', 'numbat rule')
        self.write(self.home / 'drive' / 'memory', 'far.md', 'wombat rule')
        link = self.home / 'projects' / 'far' / 'memory'
        link.parent.mkdir()
        os.symlink(str(self.home / 'drive' / 'memory'), str(link))
        self.run_cli('ingest')
        os.rename(str(self.home / 'drive'), str(self.home / 'unplugged'))
        self.assertIn('not open to you: ' + str(link), self.run_cli('ingest'))
        self.assertIn('far.md', self.run_cli('search', 'wombat'))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs named pipes')
    def test_a_named_pipe_does_not_hang_ingest(self):
        self.on()
        os.mkfifo(str(self.notes / 'pipe.md'))
        p = subprocess.run([sys.executable, str(HOTMEM), 'ingest'], env=self.env, capture_output=True, text=True,
                           timeout=15)
        self.assertIn('pipe.md', p.stdout)

    def test_letters_stored_apart_from_their_accents_are_found(self):
        """macOS file names and some exports are decomposed (NFD); people type the composed letter."""
        self.on()
        self.write(self.raw, unicodedata.normalize('NFD', 'чайник') + '.txt', unicodedata.normalize('NFD', 'синий'))
        self.run_cli('ingest')
        self.run_cli('search', 'чайник')
        self.run_cli('search', 'синий')

    def test_front_matter_with_bom_and_any_line_ending(self):
        self.on()
        for i, end in enumerate(('\n', '\r\n', '\r')):
            text = '\ufeff' + end.join(['---', 'title: "Paint %d"' % i, 'date: 2024-01-02', '---', 'wombat'])
            self.write(self.raw, '%d.md' % i, text)
        self.run_cli('ingest')
        out = self.run_cli('search', 'wombat')
        for i in range(3):
            self.assertIn('- [raw · 2024-01-02] Paint %d |' % i, out)

    def test_a_number_that_is_not_a_date(self):
        self.on()
        self.write(self.raw, 'order 2024-55-99.txt', 'wombat')
        self.run_cli('ingest')
        self.assertIn('- [raw · undated]', self.run_cli('search', 'wombat'))

    def test_jsonl_that_hotmem_roots_reads_is_not_reported_as_skipped(self):
        self.env['HOTMEM_RAW'] = str(self.sessions)
        self.assertNotIn('skipped', self.run_cli('ingest'))

    def test_a_file_full_of_key_headers_does_not_stall_ingest(self):
        """1 MB of BEGIN lines without an END took over a minute; a complete key must still be masked."""
        self.on()
        begin, end = '-----BEGIN ' + 'PRIVATE KEY-----', '-----END ' + 'PRIVATE KEY-----'
        self.write(self.raw, 'keys.txt', '\n'.join([begin, 'wombat', end, 'numbat'] + [begin] * 37000))
        p = subprocess.run([sys.executable, str(HOTMEM), 'ingest'], env=self.env, capture_output=True, text=True,
                           timeout=20)
        self.assertIn('ok:', p.stdout)
        self.run_cli('search', 'numbat')
        self.run_cli('search', 'wombat', rc=1)


if __name__ == '__main__':
    unittest.main()
