import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import hotmem


class FrontMatterTest(unittest.TestCase):
    def test_empty_block_ends_before_the_first_heading(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "2026-03-04.md"
            path.write_text("---\n---\n# Example\ntitle: body\n2020-01-01\n---\nNotes", encoding="utf-8")
            data = hotmem.parse_text(path, "raw")
            self.assertEqual(data["title"], "Example")
            self.assertEqual(data["rows"][0][2], "2026-03-04")
            path.write_text("---\ntitle: Metadata\n---\n# Example", encoding="utf-8")
            self.assertEqual(hotmem.parse_text(path, "raw")["title"], "Metadata")
