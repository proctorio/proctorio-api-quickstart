#!/usr/bin/env python3
"""check_request.py - offline checker for Proctorio launch request bodies.

Usage:
    python3 python/check_request.py presets/01-lockdown-only.json
    python3 python/check_request.py presets/*.json
    python3 python/check_request.py --endpoint reviewer presets/08-reviewer-launch.json

Prints "OK <file>" or "FAIL <file>" followed by a numbered list of problems.
WARN and NOTE lines may follow either result; they never change the exit code.
Exit code: 0 = every file OK, 1 = at least one problem (or unreadable file).

Standard library only, Python 3.9+. Nothing is sent anywhere.

Every rule below is derived from Proctorio's PUBLIC API description
(https://{region}.proctorapi.com/swagger.json, v2.0.138, and https://proctorio.com/developers).
The quoted text next to each rule is the public spec/docs wording it comes from.
Rules marked "spec constraint" come from a schema keyword (maxLength, pattern,
minimum ...) rather than from description prose.

Limits: this is a convenience check built from public text, not Proctorio's
validator. A body that passes here can still be rejected by the API, and (rarely)
a body rejected here could be accepted by the API. The API's own answer wins.
"""
import argparse
import difflib
import json
import re
import sys
from urllib.parse import urlsplit

ENDPOINT_PATHS = {
    "candidate": "/v2/candidate/launch",
    "reviewer": "/v2/reviewer/launch",
    "live": "/v2/live/launch",
}

# --------------------------------------------------------------------------
# Field tables (names, types, ranges) copied from the public spec.
# --------------------------------------------------------------------------

# Spec "required" lists: candidateLaunchRequestV2, reviewerLaunchRequestV2,
# liveLaunchRequestV2.
REQUIRED = {
    "candidate": ["launch_url", "exam_start", "exam_take", "exam_end", "exam_settings", "user_id"],
    "reviewer": ["exam_settings", "user_id"],
    "live": ["user_id"],
}

# Top-level properties of each request schema in the public spec.
TOP_KEYS = {
    "candidate": {
        "pre_auth", "launch_url", "exam_start", "exam_take", "exam_end", "expire",
        "exam_settings", "redirect_url", "redirect_settings", "attempt_id", "resume",
        "domain", "display_name", "extension_allowlist_url", "break_settings",
        "branding", "post_auth", "pre_auth_bypass", "user_id", "exam_tag",
        "section_id", "roster_url",
    },
    "reviewer": {
        "expire", "behavior_settings", "exam_settings", "domain", "branding",
        "generate_info", "user_id", "exam_tag", "section_id", "roster_url",
    },
    "live": {
        "expire", "exam_name", "behavior_settings", "proctor_settings", "user_id",
        "exam_tag", "section_id", "roster_url",
    },
}

# Candidate-only fields: used to guess the endpoint and to give a hint.
CANDIDATE_ONLY = {
    "launch_url", "exam_start", "exam_take", "exam_end", "pre_auth", "post_auth",
    "pre_auth_bypass", "redirect_url", "redirect_settings", "attempt_id", "resume",
    "display_name", "extension_allowlist_url", "break_settings",
}

# Spec constraint: maxLength per string field (minLength is 1 for all of them).
MAX_LEN = {
    "pre_auth": 600, "launch_url": 600, "exam_start": 600, "exam_take": 1000,
    "exam_end": 600, "redirect_url": 600, "attempt_id": 36, "domain": 100,
    "display_name": 100, "extension_allowlist_url": 600, "post_auth": 600,
    "user_id": 36, "exam_tag": 100, "section_id": 100, "roster_url": 600,
    "exam_name": 100,
}

# Spec constraint: expire minimum 1; maximum 18000 (candidate), 3600 (reviewer, live).
EXPIRE_MAX = {"candidate": 18000, "reviewer": 3600, "live": 3600}

# examSettingsRequestV2 property types.
BOOL_SETTINGS = [
    "record_video", "record_audio", "record_screen", "record_web_traffic",
    "verify_video", "verify_audio", "verify_desktop", "verify_signature",
    "disable_clipboard", "close_tabs", "one_screen", "disable_printing",
    "block_downloads", "clear_cache", "disable_right_click", "whiteboard",
    "disable_extensions", "live_proctor", "mobile", "advanced_program_detection",
    "advanced_hardware_detection", "advanced_vm_detection",
]
# Spec "enum" lists: record_desk 0-2, verify_id 0-2, full_screen 0-3, tabs 0-2,
# calculator 0-3, strict_apps_validation 0-1.
INT_SETTINGS = {
    "record_desk": (0, 2),
    "verify_id": (0, 2),
    "full_screen": (0, 3),
    "tabs": (0, 2),
    "calculator": (0, 3),
    "strict_apps_validation": (0, 1),
}
ARRAY_SETTINGS = ["allowed_macos_apps", "allowed_windows_apps"]
KNOWN_SETTINGS = set(BOOL_SETTINGS) | set(INT_SETTINGS) | set(ARRAY_SETTINGS)

# Spec: behaviorSettingsV2Request -> frameMetricsV2Request (integers 0-5),
# examMetricsV2Request (booleans).
FRAME_METRICS = ["navigating_away", "keystrokes", "copy_paste", "browser_resize",
                 "audio_levels", "head_movement", "multiple_faces", "leaving_room"]
EXAM_METRICS = ["navigating_away", "keystrokes", "copy_paste", "browser_resize",
                "audio_levels", "head_movement", "multiple_faces", "mouse_movement",
                "scrolling", "clicking", "exam_duration", "start_time", "end_time",
                "exam_collusion"]

# user_id / attempt_id spec constraint: pattern ^[a-zA-Z0-9-]*$ (and length 1-36).
ID_CHARS = re.compile(r"[A-Za-z0-9-]")
# exam_tag spec constraint: pattern ^(?!goodbye$|support$|update$|setup$|invalid$).*
EXAM_TAG_RESERVED = ("goodbye", "support", "update", "setup", "invalid")
# branding colours: 'six-digit code, without the #' (hex colour code).
HEX6 = re.compile(r"[0-9A-Fa-f]{6}")
# Both spellings appear in the public material (spec: "post_message_nofication",
# Getting Started guide: "post_message_notification"), so accept either.
POST_MESSAGE_VALUES = ("post_message_nofication", "post_message_notification")
PLACEHOLDER_HOST = re.compile(r"YOUR-HOST", re.IGNORECASE)


class Report:
    def __init__(self):
        self.problems = []
        self.warnings = []
        self.notes = []

    def problem(self, msg):
        self.problems.append(msg)

    def warn(self, msg):
        self.warnings.append(msg)

    def note(self, msg):
        self.notes.append(msg)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _show(v):
    text = json.dumps(v, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + "..."


def _bad_chars(value, allowed):
    seen = []
    for ch in value:
        if not allowed.fullmatch(ch) and ch not in seen:
            seen.append(ch)
    names = []
    for ch in seen:
        if ch == " ":
            names.append("space")
        elif ch == "\t":
            names.append("tab")
        elif ch in "\r\n":
            names.append("line break")
        else:
            names.append(repr(ch))
    return ", ".join(names)


def _regex_compile(pattern):
    """Compile with Python's re. Python and .NET (the API's engine is not
    public) differ in small ways; the one common difference handled here is the
    .NET named group (?<name>...) which Python spells (?P<name>...)."""
    converted = re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", pattern)
    return re.compile(converted)


def _str_field(r, path, value, max_len=None):
    """Type, non-empty (spec minLength 1) and maxLength checks. True if usable."""
    if not isinstance(value, str):
        r.problem('%s must be a string, got %s.' % (path, _show(value)))
        return False
    if value == "":
        r.problem("%s must not be empty (spec minLength 1)." % path)
        return False
    if max_len and len(value) > max_len:
        r.problem("%s is %d characters long; the spec allows at most %d." % (path, len(value), max_len))
        return False
    return True


def _https_url(r, path, value, strict=True):
    """Public docs, Getting Started: 'HTTPS-enabled exam URLs (required for
    proctoring)'. strict=True -> problem; strict=False -> only a WARN when a
    non-https scheme is present."""
    if not isinstance(value, str) or value == "":
        return
    parts = urlsplit(value)
    if strict:
        if parts.scheme.lower() != "https" or not parts.netloc:
            r.problem('%s must be an absolute https:// URL, got "%s".' % (path, value))
            return
    elif parts.scheme and parts.scheme.lower() != "https" and "://" in value:
        r.warn('%s uses "%s://"; the public docs ask for HTTPS URLs.' % (path, parts.scheme))
        return
    if PLACEHOLDER_HOST.search(value):
        r.warn("%s still contains the placeholder host YOUR-HOST; replace it with a URL you host." % path)


def detect_endpoint(body):
    """Best guess at which endpoint a body is for. Candidate unless the body has
    no candidate-only field at all."""
    if not isinstance(body, dict):
        return "candidate"
    if CANDIDATE_ONLY & set(body):
        return "candidate"
    if "proctor_settings" in body or "exam_name" in body:
        return "live"
    if "exam_settings" in body:
        return "reviewer"
    return "candidate"


# --------------------------------------------------------------------------
# exam_settings
# --------------------------------------------------------------------------

def _check_exam_settings(r, settings, body, endpoint):
    if not isinstance(settings, dict):
        r.problem("exam_settings must be a JSON object.")
        return
    for key in settings:
        if key not in KNOWN_SETTINGS:
            hint = difflib.get_close_matches(key, sorted(KNOWN_SETTINGS), n=1)
            r.warn('exam_settings.%s is not in the public spec%s.' % (
                key, '; did you mean "%s"?' % hint[0] if hint else ""))

    def on(k):
        return settings.get(k) is True

    def val(k):
        return settings.get(k)

    # Types and enum ranges (spec: boolean / integer enum properties).
    for key in BOOL_SETTINGS:
        if key in settings and not isinstance(settings[key], bool):
            r.problem("exam_settings.%s must be true or false, got %s." % (key, _show(settings[key])))
    for key, (lo, hi) in INT_SETTINGS.items():
        if key in settings:
            v = settings[key]
            if not _is_int(v) or not lo <= v <= hi:
                r.problem("exam_settings.%s must be an integer from %d to %d, got %s." % (key, lo, hi, _show(v)))

    def needs(setting, prereq, why=None):
        if not on(prereq):
            state = "false" if val(prereq) is False else "not set"
            r.problem("exam_settings.%s needs exam_settings.%s: true, but %s is %s.%s" % (
                setting, prereq, prereq, state, " (%s)" % why if why else ""))

    # record_desk: "1 ... Requires the following settings to be set to true:
    # record_video." / "2 ... Requires the record_video setting to be set to true."
    if val("record_desk") in (1, 2) and _is_int(val("record_desk")):
        needs("record_desk %d" % val("record_desk"), "record_video")
    # verify_video: "Requires the following settings to be set to true: record_video."
    if on("verify_video"):
        needs("verify_video", "record_video")
    # verify_audio: "... Requires the following settings to be set to true: record_audio."
    if on("verify_audio"):
        needs("verify_audio", "record_audio")
    # verify_desktop: "... Requires the following settings to be set to true: record_screen."
    if on("verify_desktop"):
        needs("verify_desktop", "record_screen")
    # verify_id 2: "Requires the following settings to be set to true: record_video, verify_video."
    if val("verify_id") == 2 and _is_int(val("verify_id")):
        needs("verify_id 2", "record_video")
        needs("verify_id 2", "verify_video")
    # full_screen 1/2/3: "Requires the following settings to be set to true:
    # close_tabs, one_screen. Requires that tabs has value 1."
    fs = val("full_screen")
    if _is_int(fs) and fs in (1, 2, 3):
        needs("full_screen %d" % fs, "close_tabs")
        needs("full_screen %d" % fs, "one_screen")
        if val("tabs") != 1:
            state = "not set" if "tabs" not in settings else "%s" % _show(val("tabs"))
            r.problem("exam_settings.full_screen %d needs exam_settings.tabs: 1, but tabs is %s." % (fs, state))
    # live_proctor: "... Requires the record_video setting to be set to true."
    if on("live_proctor"):
        needs("live_proctor", "record_video")
        if on("record_video") and not on("verify_video"):
            r.note("The public docs' Getting Started table also lists verify_video for live_proctor; "
                   "the public spec text requires only record_video. Preset 07 sets both.")
    # mobile: "Requires use of pre_auth in launch request. Not compatible with verify_id: 2 setting"
    if on("mobile"):
        if endpoint == "candidate" and not body.get("pre_auth"):
            r.problem("exam_settings.mobile needs a top-level pre_auth URL in the launch request.")
        if val("verify_id") == 2 and _is_int(val("verify_id")):
            r.problem("exam_settings.mobile is not compatible with exam_settings.verify_id 2.")
    # advanced_*: "Requires use of the Secure Companion application."
    adv = [k for k in ("advanced_program_detection", "advanced_vm_detection",
                       "advanced_hardware_detection") if on(k)]
    if adv:
        r.note("%s need%s the Secure Companion application on the test taker's computer "
               "(spec: \"Requires use of the Secure Companion application.\")." % (
                   ", ".join(adv), "s" if len(adv) == 1 else ""))
    # allowed apps: "List maximum of 10 allowed applications ... when
    # advanced_program_detection is used."
    mac = settings.get("allowed_macos_apps")
    if "allowed_macos_apps" in settings:
        if not isinstance(mac, list) or not all(isinstance(x, str) for x in mac):
            r.problem("exam_settings.allowed_macos_apps must be an array of strings (macOS bundle IDs).")
        elif len(mac) > 10:
            r.problem("exam_settings.allowed_macos_apps lists %d apps; the spec allows a maximum of 10." % len(mac))
    win = settings.get("allowed_windows_apps")
    if "allowed_windows_apps" in settings:
        if not isinstance(win, list) or not all(isinstance(x, dict) for x in win):
            r.problem("exam_settings.allowed_windows_apps must be an array of objects "
                      "(binary_name, product_name, company_name).")
        else:
            if len(win) > 10:
                r.problem("exam_settings.allowed_windows_apps lists %d apps; the spec allows a maximum of 10." % len(win))
            for i, app in enumerate(win):
                for k, v in app.items():
                    if k not in ("binary_name", "product_name", "company_name"):
                        r.warn("exam_settings.allowed_windows_apps[%d].%s is not in the public spec." % (i, k))
                    elif not isinstance(v, str) or not 1 <= len(v) <= 50:
                        r.problem("exam_settings.allowed_windows_apps[%d].%s must be a string of 1 to 50 characters." % (i, k))
    if (mac or win or "strict_apps_validation" in settings) and not on("advanced_program_detection"):
        r.note("allowed_macos_apps, allowed_windows_apps and strict_apps_validation are described as used "
               "together with advanced_program_detection, which is not turned on.")


# --------------------------------------------------------------------------
# Other top-level objects
# --------------------------------------------------------------------------

def _check_branding(r, branding):
    if not isinstance(branding, dict):
        r.problem("branding must be a JSON object.")
        return
    for key, v in branding.items():
        if key in ("primary_color", "secondary_color"):
            # "The value must be a six-digit code, without the #."
            if not isinstance(v, str) or not HEX6.fullmatch(v):
                r.problem('branding.%s must be six hex digits without "#" (for example 1A2B3C), got %s.' % (key, _show(v)))
        elif key == "logo_url":
            if _str_field(r, "branding.logo_url", v, 600):
                _https_url(r, "branding.logo_url", v)
        else:
            r.warn("branding.%s is not in the public spec." % key)


def _check_break_settings(r, bs, settings):
    if not isinstance(bs, dict):
        r.problem("break_settings must be a JSON object.")
        return
    # Spec: required ["number", "duration"]; number 1-10, duration 1-30, on_time_exceeded 0|1.
    for key in ("number", "duration"):
        if key not in bs:
            r.problem("break_settings.%s is required when break_settings is used." % key)
    for key, lo, hi in (("number", 1, 10), ("duration", 1, 30), ("on_time_exceeded", 0, 1)):
        if key in bs and (not _is_int(bs[key]) or not lo <= bs[key] <= hi):
            r.problem("break_settings.%s must be an integer from %d to %d, got %s." % (key, lo, hi, _show(bs[key])))
    for key in ("cumulative", "desk_scan_after_break"):
        if key in bs and not isinstance(bs[key], bool):
            r.problem("break_settings.%s must be true or false." % key)
    # desk_scan_after_break: "Requires the record_video setting to be set to true."
    if bs.get("desk_scan_after_break") is True and not (isinstance(settings, dict) and settings.get("record_video") is True):
        r.problem("break_settings.desk_scan_after_break needs exam_settings.record_video: true.")
    for key in bs:
        if key not in ("number", "duration", "cumulative", "on_time_exceeded", "desk_scan_after_break"):
            r.warn("break_settings.%s is not in the public spec." % key)


def _check_behavior_settings(r, bs):
    if not isinstance(bs, dict):
        r.problem("behavior_settings must be a JSON object.")
        return
    for key, v in bs.items():
        if key == "frame_metrics" and isinstance(v, dict):
            for k, x in v.items():
                if k not in FRAME_METRICS:
                    r.warn("behavior_settings.frame_metrics.%s is not in the public spec." % k)
                elif not _is_int(x) or not 0 <= x <= 5:
                    r.problem("behavior_settings.frame_metrics.%s must be an integer from 0 to 5." % k)
        elif key == "exam_metrics" and isinstance(v, dict):
            for k, x in v.items():
                if k not in EXAM_METRICS:
                    r.warn("behavior_settings.exam_metrics.%s is not in the public spec." % k)
                elif not isinstance(x, bool):
                    r.problem("behavior_settings.exam_metrics.%s must be true or false." % k)
        elif key in ("frame_metrics", "exam_metrics"):
            r.problem("behavior_settings.%s must be a JSON object." % key)
        else:
            r.warn("behavior_settings.%s is not in the public spec." % key)


# --------------------------------------------------------------------------
# Entry point for a parsed body
# --------------------------------------------------------------------------

def check_body(body, endpoint="candidate"):
    """Return a Report for a parsed JSON body. endpoint: candidate|reviewer|live."""
    r = Report()
    if not isinstance(body, dict):
        r.problem("The request body must be a JSON object.")
        return r

    # Unknown top-level keys.
    for key in body:
        if key not in TOP_KEYS[endpoint]:
            hint = difflib.get_close_matches(key, sorted(TOP_KEYS[endpoint]), n=1)
            r.warn('"%s" is not a field of %s in the public spec%s.' % (
                key, ENDPOINT_PATHS[endpoint], '; did you mean "%s"?' % hint[0] if hint else ""))

    # Required fields (spec "required").
    missing = [k for k in REQUIRED[endpoint] if k not in body]
    for k in missing:
        r.problem("%s is required." % k)
    if endpoint == "candidate" and len(missing) >= 4 and not (CANDIDATE_ONLY & set(body)):
        r.note("This looks like a reviewer or live body. Use --endpoint reviewer or --endpoint live.")

    # user_id: "Must contain an alphanumeric (hyphens also acceptable) value,
    # unique to this specific user."  Spec constraint: length 1-36.
    if "user_id" in body and _str_field(r, "user_id", body["user_id"], MAX_LEN["user_id"]):
        bad = _bad_chars(body["user_id"], ID_CHARS)
        if bad:
            r.problem('user_id "%s" has characters that are not allowed (%s). Use letters, digits and hyphens only.'
                      % (body["user_id"], bad))
    # attempt_id: "Must contain an alphanumeric (hyphens also acceptable) value."
    if "attempt_id" in body and _str_field(r, "attempt_id", body["attempt_id"], MAX_LEN["attempt_id"]):
        bad = _bad_chars(body["attempt_id"], ID_CHARS)
        if bad:
            r.problem('attempt_id "%s" has characters that are not allowed (%s). Use letters, digits and hyphens only.'
                      % (body["attempt_id"], bad))
    if body.get("resume") is True and "attempt_id" not in body:
        r.warn('resume: true refers to a previous attempt ("see attempt_id"), but attempt_id is not set.')
    if "resume" in body and not isinstance(body["resume"], bool):
        r.problem("resume must be true or false.")

    # exam_tag: "The exam_tag can't contain spacing and it can't contain NON-ASCII characters."
    if "exam_tag" in body and _str_field(r, "exam_tag", body["exam_tag"], MAX_LEN["exam_tag"]):
        tag = body["exam_tag"]
        if re.search(r"\s", tag):
            r.problem('exam_tag "%s" must not contain spaces.' % tag)
        if not tag.isascii():
            r.problem('exam_tag "%s" must be ASCII only (no accents or other non-ASCII characters).' % tag)
        if tag in EXAM_TAG_RESERVED:
            r.problem('exam_tag "%s" is a reserved value (spec pattern excludes: %s).' % (tag, ", ".join(EXAM_TAG_RESERVED)))

    # section_id: "The section_id parameter is dependent upon the roster_url
    # parameter, and it can't be used without it."
    if "section_id" in body:
        _str_field(r, "section_id", body["section_id"], MAX_LEN["section_id"])
        if "roster_url" not in body:
            r.problem("section_id can't be used without roster_url.")
    if "roster_url" in body and _str_field(r, "roster_url", body["roster_url"], MAX_LEN["roster_url"]):
        _https_url(r, "roster_url", body["roster_url"])
    if "exam_name" in body:
        _str_field(r, "exam_name", body["exam_name"], MAX_LEN["exam_name"])
    if "display_name" in body:
        _str_field(r, "display_name", body["display_name"], MAX_LEN["display_name"])

    # expire: "Must be an integer value." Spec constraint: 1 to 18000 (candidate), 1 to 3600 (reviewer, live).
    if "expire" in body:
        e = body["expire"]
        top = EXPIRE_MAX[endpoint]
        if not _is_int(e) or not 1 <= e <= top:
            r.problem("expire must be an integer from 1 to %d seconds, got %s." % (top, _show(e)))

    # URLs.
    if "launch_url" in body and _str_field(r, "launch_url", body["launch_url"], MAX_LEN["launch_url"]):
        # "Must contain a valid absolute URL ..."
        _https_url(r, "launch_url", body["launch_url"])
    for key in ("extension_allowlist_url", "redirect_url"):
        if key in body and _str_field(r, key, body[key], MAX_LEN[key]):
            _https_url(r, key, body[key])
    if "redirect_url" in body:
        r.note("redirect_url is marked deprecated in the public spec; redirect_settings is its newer form.")
    if "redirect_settings" in body:
        rs = body["redirect_settings"]
        if not isinstance(rs, dict):
            r.problem("redirect_settings must be a JSON object.")
        else:
            for k, v in rs.items():
                if k in ("graceful_submission_url", "ungraceful_submission_url"):
                    if _str_field(r, "redirect_settings.%s" % k, v, 600):
                        _https_url(r, "redirect_settings.%s" % k, v)
                else:
                    r.warn("redirect_settings.%s is not in the public spec." % k)
    for key in ("pre_auth", "post_auth", "domain"):
        if key in body and _str_field(r, key, body[key], MAX_LEN[key]):
            _https_url(r, key, body[key], strict=False)
    # post_auth: "Post_auth requires pre_auth."
    if "post_auth" in body and "pre_auth" not in body:
        r.problem("post_auth needs pre_auth (spec: \"Post_auth requires pre_auth.\").")
    if "pre_auth_bypass" in body and not isinstance(body["pre_auth_bypass"], bool):
        r.problem("pre_auth_bypass must be true or false.")

    # exam_start / exam_take / exam_end: regular expressions.
    compiled = {}
    for key in ("exam_start", "exam_take", "exam_end"):
        if key not in body or not _str_field(r, key, body[key], MAX_LEN[key]):
            continue
        value = body[key]
        if key in ("exam_take", "exam_end") and value in POST_MESSAGE_VALUES:
            # Single-page apps: 'the "exam_take" should have a "post_message_nofication" value.'
            r.note('%s is the postMessage marker "%s": your exam page must call window.top.postMessage('
                   '["exam_state_change", "%s"], "https://getproctorio.com". The public spec spells the '
                   'marker "post_message_nofication" and the Getting Started guide "post_message_notification"; '
                   'confirm the accepted spelling with Proctorio.' % (key, value, key))
            continue
        try:
            compiled[key] = _regex_compile(value)
        except re.error as exc:
            r.problem("%s is not a valid regular expression: %s." % (key, exc))
            continue
        stripped = value[1:] if value.startswith("^") else value
        if not (stripped.startswith("https://") or stripped.startswith("https:\\/\\/")):
            r.warn("%s does not start with a literal https://; the public docs require HTTPS exam URLs, "
                   "so make sure the pattern cannot match http:// pages." % key)
    # launch_url vs exam_start: 'The "launch_url" value should be included in the "exam_start" regex pattern'
    if "exam_start" in compiled and isinstance(body.get("launch_url"), str) and body["launch_url"]:
        if not compiled["exam_start"].search(body["launch_url"]):
            r.problem('launch_url does not match the exam_start pattern (spec: the launch_url value "should be '
                      'included in the exam_start regex pattern").')

    # Objects.
    if "exam_settings" in body:
        _check_exam_settings(r, body["exam_settings"], body, endpoint)
    if "branding" in body:
        _check_branding(r, body["branding"])
    if "break_settings" in body:
        _check_break_settings(r, body["break_settings"], body.get("exam_settings"))
    if "behavior_settings" in body:
        _check_behavior_settings(r, body["behavior_settings"])
    if "proctor_settings" in body:
        ps = body["proctor_settings"]
        if not isinstance(ps, dict):
            r.problem("proctor_settings must be a JSON object.")
        else:
            for k, v in ps.items():
                if k not in ("break_allowed", "desk_scan_allowed", "interrupt_allowed", "kickout_allowed"):
                    r.warn("proctor_settings.%s is not in the public spec." % k)
                elif not isinstance(v, bool):
                    r.problem("proctor_settings.%s must be true or false." % k)
    if "generate_info" in body:
        gi = body["generate_info"]
        if not isinstance(gi, dict):
            r.problem("generate_info must be a JSON object.")
        else:
            for k, v in gi.items():
                if k not in ("id", "attempt_number"):
                    r.warn("generate_info.%s is not in the public spec." % k)
                else:
                    _str_field(r, "generate_info.%s" % k, v, 100)
    return r


def _no_dups(pairs):
    out = {}
    dups = []
    for k, v in pairs:
        if k in out:
            dups.append(k)
        out[k] = v
    if dups:
        out["\0duplicates"] = dups
    return out


def load_body(path):
    """Return (body, Report-with-parse-problems). body is None if unreadable."""
    r = Report()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        r.problem("Cannot read the file: %s." % exc.strerror)
        return None, r
    try:
        body = json.loads(text, object_pairs_hook=_no_dups)
    except ValueError as exc:
        r.problem("The file is not valid JSON: %s." % exc)
        return None, r
    return _strip_dups(body, r), r


def _strip_dups(node, r, path=""):
    if isinstance(node, dict):
        dups = node.pop("\0duplicates", None)
        if dups:
            for k in dups:
                r.warn('Duplicate key "%s"%s: only the last value is used.' % (k, " in " + path if path else ""))
        for k, v in node.items():
            _strip_dups(v, r, (path + "." if path else "") + k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _strip_dups(v, r, "%s[%d]" % (path, i))
    return node


def check_file(path, endpoint="auto"):
    """Return (endpoint_used, Report) for a file path."""
    body, r = load_body(path)
    if body is None:
        return (endpoint if endpoint != "auto" else "candidate"), r
    used = detect_endpoint(body) if endpoint == "auto" else endpoint
    rep = check_body(body, used)
    rep.problems = r.problems + rep.problems
    rep.warnings = r.warnings + rep.warnings
    return used, rep


def format_report(label, endpoint, rep):
    lines = []
    if rep.problems:
        n = len(rep.problems)
        lines.append("FAIL %s (%s launch body): %d problem%s" % (label, endpoint, n, "" if n == 1 else "s"))
        for i, p in enumerate(rep.problems, 1):
            lines.append("  %d. %s" % (i, p))
    else:
        lines.append("OK %s (%s launch body)" % (label, endpoint))
    for w in rep.warnings:
        lines.append("  WARN: %s" % w)
    for n_ in rep.notes:
        lines.append("  NOTE: %s" % n_)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Offline check of a Proctorio launch request body against the public API spec. "
                    "Prints OK or a numbered list of problems. Sends nothing.")
    ap.add_argument("files", nargs="+", help="JSON request body file(s)")
    ap.add_argument("--endpoint", choices=["auto", "candidate", "reviewer", "live"], default="auto",
                    help="which launch endpoint the body is for (default: auto-detect from the fields)")
    args = ap.parse_args(argv)
    failed = False
    for path in args.files:
        used, rep = check_file(path, args.endpoint)
        print(format_report(path, used, rep))
        failed = failed or bool(rep.problems)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
