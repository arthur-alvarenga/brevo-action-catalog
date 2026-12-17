import unittest
from unittest.mock import Mock

from scripts.replay_segment import replay


NAME = "monarch-replay-fixture"
BODY = {"name": "original", "fe_query": {}, "category_id": "fixture", "source": "fixture"}
EMPTY = {"count": 0, "segments": []}
CREATED = {"count": 1, "segments": [{"id": 42, "segmentName": NAME}]}


class ReplayTest(unittest.TestCase):
    def test_uses_fresh_name_and_verifies_the_written_id(self):
        read = Mock(side_effect=[EMPTY, CREATED])
        write = Mock(return_value=42)
        result = replay(read, write, BODY, NAME)
        write.assert_called_once_with(dict(BODY, name=NAME))
        self.assertEqual(read.call_count, 2)
        self.assertEqual(result["status"], "verified")

    def test_unusable_baseline_prevents_the_write(self):
        write = Mock()
        result = replay(Mock(return_value={}), write, BODY, NAME)
        write.assert_not_called()
        self.assertEqual(result["reason"], "baseline_not_absent")

    def test_ambiguous_write_checks_state_without_a_second_write(self):
        read = Mock(side_effect=[EMPTY, CREATED])
        write = Mock(side_effect=TimeoutError)
        result = replay(read, write, BODY, NAME)
        write.assert_called_once()
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["verification"]["segment_id"], 42)
