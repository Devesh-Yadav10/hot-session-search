import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from unittest.mock import patch

import hotmem


class DurationTest(unittest.TestCase):
    def test_overflow_is_usage_error(self):
        large = "9" * 400
        with patch.object(hotmem, "ingest") as ingest, patch.object(hotmem, "DB") as db:
            self.assertEqual(hotmem.main(["hotmem", "ingest", "--budget", large]), hotmem.USAGE)
            self.assertEqual(hotmem.search_cli(["--recent=" + large, "example"]), hotmem.USAGE)
            ingest.assert_not_called()
            db.exists.assert_not_called()
            hotmem.main(["hotmem", "ingest", "--budget", "0.5"])
            ingest.assert_called_once_with(budget=0.5)
