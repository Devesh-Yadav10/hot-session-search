import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import hotmem


class MessageListTest(unittest.TestCase):
    def test_invalid_entries_count_as_unread(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "example.json"
            path.write_text('{"messages":[null,{"role":"user","content":"sample request"},42]}',
                            encoding="utf-8")
            result = hotmem.parse_file(path)
            self.assertEqual(result["unread_lines"], 2)
            self.assertEqual(len(result["rows"]), 1)
