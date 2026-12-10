"""Tests for common/utils.py."""

import json
import unittest
from unittest.mock import MagicMock, patch

from common.utils import call_nba_api_with_retry


class TestCallNbaApiWithRetry(unittest.TestCase):

    @patch("common.utils.time.sleep")
    def test_retry(self, _sleep):
        """Empty API bodies are retried; other errors are raised at once."""
        empty_body = json.JSONDecodeError("Expecting value", "", 0)
        fn = MagicMock(side_effect=[empty_body, empty_body, "data"])
        self.assertEqual(call_nba_api_with_retry(fn), "data")
        self.assertEqual(fn.call_count, 3)

        fn = MagicMock(side_effect=empty_body)
        with self.assertRaises(json.JSONDecodeError):
            call_nba_api_with_retry(fn, max_retries=2)
        self.assertEqual(fn.call_count, 2)

        fn = MagicMock(side_effect=KeyError("resultSets"))
        with self.assertRaises(KeyError):
            call_nba_api_with_retry(fn)
        self.assertEqual(fn.call_count, 1)


if __name__ == "__main__":
    unittest.main()
