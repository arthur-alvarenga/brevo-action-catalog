import unittest

from scripts.check_segment import check_segment


NAME = "monarch-segment-feasibility"


def segment(segment_id, name=NAME):
    return {"id": segment_id, "segmentName": name}


class SegmentVerificationTest(unittest.TestCase):
    def setUp(self):
        self.baseline = check_segment(lambda _: {"count": 0, "segments": []}, NAME)

    def after(self, segments, write_id=None):
        return check_segment(
            lambda _: {"count": len(segments), "segments": segments},
            NAME,
            baseline=self.baseline,
            write_id=write_id,
        )

    def test_fresh_name_then_verified_match(self):
        self.assertEqual(self.baseline["status"], "absent")
        result = self.after([segment(41)], write_id=41)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["segment_id"], 41)

    def test_missing_duplicate_and_mismatched_results_are_unverified(self):
        for segments, write_id, reason in (
            ([], None, "expected_one_match"),
            ([segment(41), segment(42)], None, "expected_one_match"),
            ([segment(42)], 41, "write_id_mismatch"),
        ):
            with self.subTest(reason=reason, segments=segments):
                result = self.after(segments, write_id)
                self.assertEqual(result["status"], "unverified")
                self.assertEqual(result["reason"], reason)

    def test_requires_a_fresh_baseline(self):
        existing = check_segment(lambda _: {"segments": [segment(41)]}, NAME)
        self.assertEqual(existing["status"], "already_exists")
        result = check_segment(lambda _: self.fail("Unexpected read"), NAME, baseline=existing)
        self.assertEqual(result["reason"], "missing_matching_baseline")

    def test_checks_later_pages(self):
        pages = {
            0: {"count": 51, "segments": [segment(i, "Other") for i in range(50)]},
            50: {"count": 51, "segments": [segment(51)]},
        }
        result = check_segment(pages.__getitem__, NAME, baseline=self.baseline)
        self.assertEqual(result["segment_id"], 51)

    def test_incomplete_listing_cannot_prove_absence(self):
        result = check_segment(lambda _: {"count": 2, "segments": [segment(41, "Other")]}, NAME)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "invalid_listing")

    def test_empty_object_cannot_prove_absence(self):
        result = check_segment(lambda _: {}, NAME)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "invalid_listing")
