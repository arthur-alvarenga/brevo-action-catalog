"""Replay one saved-segment creation and verify it through the public API."""

import argparse
import json
import os
from pathlib import Path
import stat
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from uuid import uuid4

from scripts.check_segment import NoRedirect, check_segment, segment_reader


CREATE_URL = "https://segments-api.brevo.com/segment"
BODY_FIELDS = {"name", "fe_query", "category_id", "source"}


def captured_body(har):
    candidates = []
    for entry in har["log"]["entries"]:
        request = entry["request"]
        url = urlsplit(request["url"])
        if request["method"] != "POST" or url.geturl() != CREATE_URL:
            continue
        if entry["response"]["status"] == 201:
            candidates.append(json.loads(request["postData"]["text"]))
    if len(candidates) != 1:
        raise ValueError("Expected exactly one successful segment creation in the capture.")
    body = candidates[0]
    if (
        not isinstance(body, dict)
        or set(body) != BODY_FIELDS
        or not isinstance(body["fe_query"], dict)
        or any(not isinstance(body[key], str) for key in BODY_FIELDS - {"fe_query"})
    ):
        raise ValueError("Unexpected segment creation body.")
    return body


def read_cookie(path):
    with path.open(encoding="utf-8") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("The cookie file must be owned by you and private (chmod 600).")
        cookie = source.read(16_385).strip()
    if not cookie or len(cookie) > 16_384 or not cookie.isascii() or any(ord(c) < 32 for c in cookie):
        raise ValueError("Expected only the value of one Cookie header.")
    return cookie


def create_segment(cookie, body):
    request = Request(
        CREATE_URL,
        data=json.dumps(body).encode(),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Cookie": cookie,
            "Origin": "https://app.brevo.com",
            "Referer": "https://app.brevo.com/",
        },
        method="POST",
    )
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        status = response.status
        result = json.load(response)
    if status != 201 or not isinstance(result, dict) or not isinstance(result.get("data"), dict):
        raise ValueError("Unexpected creation response.")
    segment_id = result["data"].get("id")
    if type(segment_id) is not int or segment_id < 1:
        raise ValueError("Expected a positive segment ID.")
    return segment_id


def replay(read_page, write, body, name):
    result = {"action": "create_saved_segment", "name": name}
    baseline = check_segment(read_page, name)
    if baseline["status"] != "absent":
        return dict(result, status="unverified", reason="baseline_not_absent", verification=baseline)

    try:
        segment_id = write(dict(body, name=name))
    except HTTPError as error:
        if error.code in {400, 401, 403, 404, 422}:
            return dict(result, status="failed", reason="write_http_error", http_status=error.code)
        result.update(reason="write_http_error", http_status=error.code)
    except (URLError, TimeoutError, ValueError):
        result.update(reason="write_outcome_uncertain")
    else:
        result["write_id"] = segment_id

    verification = check_segment(read_page, name, baseline=baseline, write_id=result.get("write_id"))
    return dict(result, status=verification["status"], verification=verification)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path, help="Local capture containing the observed request body")
    parser.add_argument("--cookie-file", type=Path, default=Path("/tmp/brevo-replay-cookie"))
    args = parser.parse_args()
    api_key = os.environ.get("BREVO_API_KEY")
    if not api_key:
        parser.error("Set BREVO_API_KEY in the local environment.")

    try:
        cookie = read_cookie(args.cookie_file)
        body = captured_body(json.loads(args.capture.read_text()))
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("Expected a private cookie file and a readable capture of one successful creation.")

    name = f"monarch-replay-{uuid4().hex[:12]}"
    result = replay(segment_reader(api_key), lambda values: create_segment(cookie, values), body, name)
    print(json.dumps(result))
    return 0 if result["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
