"""Read-only evidence for the Brevo saved-segment feasibility test."""

import argparse
import json
import os
from pathlib import Path
from socket import gaierror
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


SEGMENTS_URL = "https://api.brevo.com/v3/contacts/segments"
PAGE_SIZE = 50


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def segment_reader(api_key):
    opener = build_opener(NoRedirect())

    def read_page(offset):
        query = urlencode({"limit": PAGE_SIZE, "offset": offset, "sort": "desc"})
        request = Request(f"{SEGMENTS_URL}?{query}", headers={"api-key": api_key})
        with opener.open(request, timeout=15) as response:
            return json.load(response)

    return read_page


def matching_segments(read_page, name):
    seen = set()
    matches = []
    for offset in range(0, 5_000, PAGE_SIZE):
        page = read_page(offset)
        if not isinstance(page, dict) or not isinstance(page.get("segments"), list):
            raise ValueError("invalid segment list")
        segments = page["segments"]
        count = page.get("count")
        for segment in segments:
            if (
                not isinstance(segment, dict)
                or type(segment.get("id")) is not int
                or not isinstance(segment.get("segmentName"), str)
                or segment["id"] in seen
            ):
                raise ValueError("invalid or repeated segment in listing")
            seen.add(segment["id"])
            if segment["segmentName"] == name:
                matches.append(segment["id"])
        if count is not None and (type(count) is not int or count < len(seen)):
            raise ValueError("invalid segment count")
        if count == len(seen) or (count is None and len(segments) < PAGE_SIZE):
            return matches
        if len(segments) < PAGE_SIZE:
            raise ValueError("incomplete segment listing")
    raise ValueError("segment listing exceeded the test limit")


def check_segment(read_page, name, *, baseline=None, write_id=None):
    phase = "before" if baseline is None else "after"
    evidence = {"phase": phase, "name": name, "operation": "GET /v3/contacts/segments"}
    if baseline is not None and (
        baseline.get("phase") != "before"
        or baseline.get("name") != name
        or baseline.get("status") != "absent"
    ):
        return dict(evidence, status="unverified", reason="missing_matching_baseline")

    try:
        ids = matching_segments(read_page, name)
    except HTTPError as error:
        return dict(evidence, status="unverified", reason="read_http_error", http_status=error.code)
    except (URLError, TimeoutError) as error:
        reason = "read_connection_error"
        if isinstance(error, URLError) and isinstance(error.reason, gaierror):
            reason = "read_dns_error"
        return dict(evidence, status="unverified", reason=reason)
    except ValueError:
        return dict(evidence, status="unverified", reason="invalid_listing")

    if phase == "before":
        return dict(evidence, status="already_exists" if ids else "absent", match_count=len(ids))
    if len(ids) != 1:
        return dict(evidence, status="unverified", reason="expected_one_match", match_count=len(ids))
    if write_id is not None and ids[0] != write_id:
        return dict(evidence, status="unverified", reason="write_id_mismatch")
    return dict(evidence, status="verified", segment_id=ids[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="Unique name using synthetic data")
    parser.add_argument("--baseline", type=Path, help="JSON saved before replay")
    parser.add_argument("--write-id", type=int, help="Segment ID returned by the write")
    args = parser.parse_args()
    if args.write_id is not None and args.baseline is None:
        parser.error("--write-id requires --baseline.")
    api_key = os.environ.get("BREVO_API_KEY")
    if not api_key:
        parser.error("Set BREVO_API_KEY in the local environment.")
    baseline = None
    if args.baseline:
        try:
            baseline = json.loads(args.baseline.read_text())
        except (OSError, ValueError):
            parser.error("The baseline must be a readable JSON object.")
        if not isinstance(baseline, dict):
            parser.error("The baseline must be a JSON object.")
    result = check_segment(segment_reader(api_key), args.name, baseline=baseline, write_id=args.write_id)
    print(json.dumps(result))
    return 0 if result["status"] in {"absent", "verified"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
