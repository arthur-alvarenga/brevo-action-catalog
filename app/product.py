"""Identify a product from its URL and detect its authentication methods from live signals.

Each supported product is a data file in products/. Identification matches the URL's host
against the profiles; nothing product-specific lives in this module. Detection then checks what
the product itself publishes:

- REST: the OpenAPI document's securitySchemes declare the API key and where it is sent.
- MCP: the endpoint answers an unauthenticated request with 401 and a Bearer challenge.
- Browser: the sign-in page serves a password form.

A method the profile names but detection cannot confirm is still listed, marked unconfirmed,
so the reviewer sees the gap instead of a missing option.
"""

import json
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx
import yaml

PRODUCTS_DIR = Path(__file__).resolve().parent.parent / "products"
PROBE_TIMEOUT = httpx.Timeout(12.0, connect=5.0)
PASSWORD_INPUT = re.compile(r"""<input[^>]*type\s*=\s*["']?password""", re.IGNORECASE)
LABELS = {"rest": "API key", "mcp": "MCP server key", "browser": "Signed-in browser session"}


def load_profiles(directory=PRODUCTS_DIR):
    return [json.loads(path.read_text()) for path in sorted(Path(directory).glob("*.json"))]


def https_host(value):
    """Return the host of an HTTPS URL without credentials or a custom port, else None."""
    value = value.strip()
    try:
        url = urlsplit(value if "://" in value else "https://" + value)
        if url.scheme != "https" or url.username is not None or url.password is not None or url.port not in {None, 443}:
            return None
    except ValueError:
        return None
    return url.hostname


def identify(host, profiles):
    return next((profile for profile in profiles if host in profile["hosts"]), None)


def detect_rest(http, profile):
    scheme_name = profile["credentials"]["rest"]["scheme"]
    try:
        response = http.get(profile["openapi_url"], timeout=PROBE_TIMEOUT)
        response.raise_for_status()
        spec = yaml.safe_load(response.content)
        schemes = (spec.get("components") or {}).get("securitySchemes") or spec.get("securityDefinitions") or {}
    except (httpx.HTTPError, yaml.YAMLError, AttributeError):
        return False, f"Could not read the OpenAPI at {profile['openapi_url']}", LABELS["rest"]
    scheme = schemes.get(scheme_name)
    if not isinstance(scheme, dict) or scheme.get("type") not in {"apiKey", "http"}:
        return False, f"The OpenAPI does not declare the {scheme_name} security scheme", LABELS["rest"]
    where = f"{scheme.get('in')} {scheme.get('name')}" if scheme.get("type") == "apiKey" else scheme.get("scheme")
    others = sorted(name for name in schemes if name != scheme_name)
    evidence = f"OpenAPI securitySchemes declares {scheme_name} ({where})"
    if others:
        evidence += f"; also declared: {', '.join(others)}"
    return True, evidence, f"API key ({where})"


def detect_mcp(http, profile):
    try:
        # GET opens no MCP session; an unauthenticated request should meet the auth challenge.
        response = http.get(profile["mcp_url"], timeout=PROBE_TIMEOUT)
    except httpx.HTTPError:
        return False, f"Could not reach {profile['mcp_url']}"
    challenge = response.headers.get("www-authenticate", "")
    if response.status_code == 401 and challenge.lower().startswith("bearer"):
        return True, "MCP endpoint answered 401 with a Bearer challenge"
    return False, f"MCP endpoint answered {response.status_code} without a Bearer challenge"


def detect_browser(http, profile):
    try:
        response = http.get(profile["sign_in_url"], timeout=PROBE_TIMEOUT)
    except httpx.HTTPError:
        return False, f"Could not reach {profile['sign_in_url']}"
    if response.status_code == 200 and PASSWORD_INPUT.search(response.text):
        return True, f"Sign-in page {urlsplit(profile['sign_in_url']).hostname} serves a password form"
    return False, f"Sign-in page answered {response.status_code} without a password form"


def detect_auth_methods(http, profile):
    methods = []
    for method_id, credential in profile["credentials"].items():
        if method_id == "rest":
            detected, evidence, label = detect_rest(http, profile)
        elif method_id == "mcp":
            (detected, evidence), label = detect_mcp(http, profile), LABELS["mcp"]
        elif method_id == "browser":
            (detected, evidence), label = detect_browser(http, profile), LABELS["browser"]
        else:
            continue
        methods.append({
            "id": method_id, "label": label, "unlocks": credential["unlocks"], "where": credential["where"],
            "detected": detected, "evidence": evidence,
        })
    return methods
