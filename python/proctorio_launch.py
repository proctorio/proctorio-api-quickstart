#!/usr/bin/env python3
"""proctorio_launch.py - send a launch request body to the Proctorio API and print the URL.

Usage:
    export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
    export PROCTORIO_REGION=us1             # the region code your Proctorio contact gave you
    python3 python/proctorio_launch.py presets/01-lockdown-only.json --dry-run
    python3 python/proctorio_launch.py presets/01-lockdown-only.json --user-id alice-001
    python3 python/proctorio_launch.py presets/08-reviewer-launch.json --endpoint reviewer --region us1

Options:
    --user-id ID        replace user_id in the body (letters, digits, hyphens)
    --exam-tag TAG      replace exam_tag in the body
    --expire N          set expire (seconds; candidate max 18000, reviewer/live max 3600)
    --endpoint E        candidate (default), reviewer or live
    --region CODE       your region code, such as us1 or eu1 (or the PROCTORIO_REGION environment variable);
                        there is no default, the API host is https://CODE.proctorapi.com
    --base-url URL      a full URL instead of a region, for a proxy or a test server
                        (or the PROCTORIO_BASE_URL environment variable); wins over --region
    --dry-run           print the exact request (key shown as YOUR_API_KEY) and send nothing
    --no-check          skip the offline check (use this to see the API's own validation answer)

Output: on success the URL is the only thing printed on stdout (status lines go to
stderr), so URL=$(python3 python/proctorio_launch.py ...) works.
Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally
(bad arguments, missing key, body failed the offline check).

The key is read only from the PROCTORIO_API_KEY environment variable. It is never
printed, never written to a file, and is scrubbed from anything the server sends back.
Standard library only, Python 3.9+.
"""
import argparse
import email.utils
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_request  # noqa: E402  (same folder)

REGION_RE = re.compile(r"[a-z]{2,3}[0-9]{1,2}")
PATHS = {
    "candidate": "/v2/candidate/launch",
    "reviewer": "/v2/reviewer/launch",
    "live": "/v2/live/launch",
}
URL_NAMES = {"candidate": "Candidate URL", "reviewer": "Reviewer URL", "live": "Proctor URL"}
MAX_RETRIES = 3          # 429 retries (4 requests at most)
MAX_WAIT_SECONDS = 120   # longest Retry-After this tool will sleep for
TIMEOUT_SECONDS = 30
USER_AGENT = "proctorio-quickstart/1.0 (python)"
LOOPBACK = ("127.0.0.1", "localhost", "::1")

# Public docs, Error Handling: "401 Error Codes".
CODES_401 = {
    "2154": ("account not active",
             "Your Proctorio account is not active. Contact your Proctorio account manager."),
    "2155": ("incorrect region",
             "This key belongs to a different region than the one in use. Use the region code your "
             "Proctorio contact gave you (--region, or PROCTORIO_REGION)."),
    "2655": ("invalid api_key",
             "The key was not accepted. Check the value of PROCTORIO_API_KEY: no quotes, no spaces, "
             "no line break at the end."),
}


def out(text=""):
    print(text, flush=True)


def err(text=""):
    print(text, file=sys.stderr, flush=True)


class Scrubber:
    """Removes the API key from any text before it is shown."""

    def __init__(self, key):
        self.key = key

    def __call__(self, text):
        if self.key:
            text = text.replace(self.key, "[redacted]")
        return text


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: the api_key header would travel with them."""

    def redirect_request(self, *args, **kwargs):
        return None


def build_request_text(url, body_text, key_shown):
    return "POST %s\napi_key: %s\nContent-Type: application/json\n\n%s" % (url, key_shown, body_text)


def parse_retry_after(value, attempt):
    """Seconds to wait. Retry-After may be a number of seconds or an HTTP date;
    fall back to exponential backoff (1, 2, 4 s) when it is missing or unreadable."""
    if value:
        value = value.strip()
        if re.fullmatch(r"\d+", value):
            return int(value), "Retry-After header"
        try:
            when = email.utils.parsedate_to_datetime(value)
            return max(0, int(when.timestamp() - time.time() + 0.999)), "Retry-After header"
        except (TypeError, ValueError):
            pass
    return 2 ** attempt, "no usable Retry-After header, using backoff"


def send_once(opener, url, data, key):
    """POST once. Returns (status, headers, body_bytes). Raises URLError on network failure."""
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "api_key": key,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    try:
        with opener.open(req, timeout=TIMEOUT_SECONDS) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.headers, exc.read()
        finally:
            exc.close()


def show_body(text, scrub, limit=1500):
    text = scrub(text).strip()
    if len(text) > limit:
        text = text[:limit] + " ...[truncated]"
    return text


def handle_400(text, scrub):
    try:
        items = json.loads(text)
    except ValueError:
        items = None
    if isinstance(items, list) and items and all(isinstance(i, dict) for i in items):
        n = len(items)
        err("400 Bad Request: Proctorio rejected the request body (%d problem%s):" % (n, "" if n == 1 else "s"))
        for i, item in enumerate(items, 1):
            names = item.get("memberNames") or []
            if not isinstance(names, list):
                names = [names]
            field = ", ".join(scrub(str(x)) for x in names) or "(no field named)"
            msg = scrub(str(item.get("errorMessage", "")))
            err("  %d. %s: %s" % (i, field, msg))
        return
    err("400 Bad Request. The response was not the documented list of validation errors:")
    err(show_body(text, scrub) or "(empty response)")


def handle_401(text, scrub):
    codes = []
    for c in re.findall(r"(?<!\d)(2154|2155|2655)(?!\d)", text):
        if c not in codes:
            codes.append(c)
    if codes:
        for c in codes:
            short, help_ = CODES_401[c]
            err("401 Unauthorized: error %s, %s." % (c, short))
            err("  " + help_)
        return
    err("401 Unauthorized. The response did not include one of the documented codes:")
    for c, (short, _) in CODES_401.items():
        err("  %s  %s" % (c, short))
    err("  Most likely the key is wrong or missing: check PROCTORIO_API_KEY.")
    body = show_body(text, scrub)
    if body:
        err("Response body: " + body)


def get_arg_parser():
    ap = argparse.ArgumentParser(
        prog="proctorio_launch.py",
        description="Send a launch request body to the Proctorio API and print the returned URL. "
                    "The API key is read from the PROCTORIO_API_KEY environment variable.")
    ap.add_argument("preset", help="JSON request body file, e.g. presets/01-lockdown-only.json")
    ap.add_argument("--user-id", help="replace user_id in the body")
    ap.add_argument("--exam-tag", help="replace exam_tag in the body")
    ap.add_argument("--expire", type=int, help="set expire (seconds)")
    ap.add_argument("--endpoint", choices=sorted(PATHS), default="candidate",
                    help="which launch endpoint to call (default: candidate)")
    ap.add_argument("--region", default=None,
                    help="region code, such as us1 or eu1 (or $PROCTORIO_REGION); there is no default")
    ap.add_argument("--base-url", default=None,
                    help="full API base URL instead of a region (or $PROCTORIO_BASE_URL)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the exact request with the key shown as YOUR_API_KEY and send nothing")
    ap.add_argument("--no-check", action="store_true",
                    help="skip the offline check, so the API's own validation can answer")
    return ap


def resolve_base_url(args):
    """The API base URL, or None (after saying why) when there is no usable region.
    Order: --base-url, --region, $PROCTORIO_BASE_URL, $PROCTORIO_REGION. There is no default region."""
    if args.base_url:
        return args.base_url
    region, source = args.region, "--region"
    if region is None:
        if os.environ.get("PROCTORIO_BASE_URL"):
            return os.environ["PROCTORIO_BASE_URL"]
        region, source = os.environ.get("PROCTORIO_REGION"), "PROCTORIO_REGION"
    if not region or not region.strip():
        err("No region given. Pass --region (for example us1 or eu1) or set PROCTORIO_REGION. "
            "Use the region code your Proctorio contact gave you; the regions are listed at "
            "https://proctorio.com/developers.")
        return None
    code = region.strip().lower()
    if not REGION_RE.fullmatch(code):
        err("%s must be a region code such as us1 or eu1, not a host name or URL (got '%s'). "
            "Use --base-url for a full URL." % (source, region.strip()))
        return None
    return "https://%s.proctorapi.com" % code


def main(argv=None):
    args = get_arg_parser().parse_args(argv)

    body, load_report = check_request.load_body(args.preset)
    if body is None:
        err("Cannot use %s:" % args.preset)
        for p in load_report.problems:
            err("  " + p)
        return 2
    if not isinstance(body, dict):
        err("%s must contain a JSON object." % args.preset)
        return 2
    if args.user_id is not None:
        body["user_id"] = args.user_id
    if args.exam_tag is not None:
        body["exam_tag"] = args.exam_tag
    if args.expire is not None:
        body["expire"] = args.expire

    # Offline check first; an invalid body is never sent.
    if not args.no_check:
        report = check_request.check_body(body, args.endpoint)
        report.warnings = load_report.warnings + report.warnings
        if report.problems:
            n = len(report.problems)
            err("Refusing to send: %d problem%s in the request body (nothing was sent)." % (n, "" if n == 1 else "s"))
            for i, p in enumerate(report.problems, 1):
                err("  %d. %s" % (i, p))
            for note in report.notes:
                err("  NOTE: " + note)
            err("Run with --no-check to send it anyway and see what the API says.")
            return 2
        for w in report.warnings:
            err("WARN: " + w)
        for note in report.notes:
            err("NOTE: " + note)

    base_arg = resolve_base_url(args)
    if base_arg is None:
        return 2
    base = base_arg.rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        err("--base-url must look like https://host (got %r)." % base_arg)
        return 2
    url = base + PATHS[args.endpoint]
    body_text = json.dumps(body, indent=2, ensure_ascii=False)

    if args.dry_run:
        err("DRY RUN: nothing was sent.")
        err()
        out(build_request_text(url, body_text, "YOUR_API_KEY"))
        return 0

    if re.search(r"YOUR-HOST", body_text, re.IGNORECASE):
        err("%s still contains the placeholder host YOUR-HOST. Copy the preset and replace those URLs with your own exam pages "
            "(see README.md), or use --dry-run to look at the request as it is. Nothing was sent." % args.preset)
        return 2
    key = os.environ.get("PROCTORIO_API_KEY", "").strip()
    if not key:
        err("PROCTORIO_API_KEY is not set.")
        err("Set it in your shell first (your Proctorio contact supplies the key separately):")
        err("  export PROCTORIO_API_KEY=...")
        err("Use --dry-run to look at the request without a key.")
        return 2
    if re.search(r"[\x00-\x1f\x7f\s]", key) or not key.isascii():
        err("PROCTORIO_API_KEY contains spaces, a line break or non-ASCII characters; check how it was copied.")
        return 2
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        err("Refusing to send the api_key over plain http:// to %s. Use an https:// base URL." % parts.hostname)
        return 2

    scrub = Scrubber(key)
    opener = urllib.request.build_opener(_NoRedirect)
    data = body_text.encode("utf-8")
    attempt = 0
    while True:
        try:
            status, headers, raw = send_once(opener, url, data, key)
        except urllib.error.URLError as exc:
            err("Could not reach %s: %s" % (base, scrub(str(exc.reason))))
            return 1
        except (OSError, ValueError) as exc:
            err("Request failed: %s" % scrub(str(exc)))
            return 1
        text = raw.decode("utf-8", errors="replace")

        if status == 429:
            if attempt >= MAX_RETRIES:
                err("429 Too Many Requests: still rate limited after %d retries. Wait a bit and try again." % MAX_RETRIES)
                return 1
            wait, why = parse_retry_after(headers.get("Retry-After"), attempt)
            if wait > MAX_WAIT_SECONDS:
                err("429 Too Many Requests: Retry-After is %d s, longer than the %d s this tool will wait. Try again later."
                    % (wait, MAX_WAIT_SECONDS))
                return 1
            attempt += 1
            err("429 Too Many Requests. Waiting %d s before retry %d of %d (%s)." % (wait, attempt, MAX_RETRIES, why))
            time.sleep(wait)
            continue
        break

    if status == 200:
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if isinstance(value, str) and value:
            err("200 OK. %s:" % URL_NAMES[args.endpoint])
            out(value)
            return 0
        if value is None and re.fullmatch(r"https?://\S+", text.strip()):
            err("200 OK. %s (the response was not JSON-quoted):" % URL_NAMES[args.endpoint])
            out(text.strip())
            return 0
        err("200 OK, but the response was not the documented JSON string:")
        err(show_body(text, scrub) or "(empty response)")
        return 1
    if status == 400:
        handle_400(text, scrub)
    elif status == 401:
        handle_401(text, scrub)
    elif 300 <= status < 400:
        err("HTTP %d: the server redirected to %s. Not following it (the api_key would go along)."
            % (status, scrub(headers.get("Location", "an unknown address"))))
        err("Check --base-url.")
    elif status >= 500:
        err("HTTP %d: Proctorio server error. The public docs suggest retrying with exponential backoff." % status)
        body = show_body(text, scrub)
        if body:
            err(body)
    else:
        err("HTTP %d: unexpected response." % status)
        body = show_body(text, scrub)
        if body:
            err(body)
    return 1


if __name__ == "__main__":
    sys.exit(main())
