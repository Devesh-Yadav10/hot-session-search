"""Composed and decomposed Unicode must have the same search semantics."""
import unicodedata

import hotmem
from helpers import HotmemTest


class UnicodeNormalizationTest(HotmemTest):
    def test_composed_and_decomposed_sessions_and_queries(self):
        composed = 'café'
        decomposed = unicodedata.normalize('NFD', composed)
        self.session('composed', ('user', 'Notes for the ' + composed))
        path = self.session('decomposed', ('user', 'Notes for the ' + decomposed))
        parsed = hotmem.parse_file(path)
        self.assertIn(composed, parsed['rows'][0][1])
        self.assertNotIn(decomposed, parsed['rows'][0][1])
        self.run_cli('ingest')
        for query in (composed, decomposed):
            with self.subTest(query=query):
                output = self.run_cli('search', query)
                self.assertIn('composed.jsonl', output)
                self.assertIn('decomposed.jsonl', output)

    def test_query_terms_keep_acronyms_and_normalize_accents(self):
        composed = 'café CI'
        self.assertEqual(hotmem._terms(composed),
                         hotmem._terms(unicodedata.normalize('NFD', composed)))
