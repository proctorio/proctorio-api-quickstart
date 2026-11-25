#!/usr/bin/env python3
"""Contract tests for every launcher in this repo, run against a local mock (tests/mock_server.py).

    python3 tests/run_tests.py                 run every language whose toolchain is installed
    python3 tests/run_tests.py --only go ruby  run just these
    python3 tests/run_tests.py --require       fail if a language's toolchain is missing (CI)

Nothing here reaches the real Proctorio API: every request goes to 127.0.0.1. All launchers share one
contract (see README.md, "What every launcher does"), and each case below checks one line of it.
Standard library only; run from anywhere.
"""
import argparse
import functools
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY = "test-key-" + secrets.token_hex(12)   # made up fresh each run: it must never show up in any output
PLACEHOLDER_PRESET = "presets/01-lockdown-only.json"   # still has YOUR-HOST in its exam URLs, so a launcher must refuse to send it
PRESET = None                                          # set in main(): that preset with the placeholder host filled in
URL = "https://exam.example/launch/abc123"


def build_go(tmp):
    out = Path(tmp) / "go-launch"
    subprocess.run(["go", "build", "-o", str(out), "."], cwd=ROOT / "go", check=True)
    # Go 1.22.0 on a recent macOS can link a binary that dyld refuses to load (no LC_UUID). If so, link
    # externally and ad-hoc sign it. This only affects that old toolchain; newer ones pass the first check.
    if sys.platform == "darwin" and subprocess.run([str(out), "--help"], capture_output=True).returncode < 0:
        subprocess.run(["go", "build", "-ldflags=-linkmode=external", "-o", str(out), "."], cwd=ROOT / "go", check=True)
        subprocess.run(["codesign", "-s", "-", "-f", str(out)], check=True, capture_output=True)
    return [str(out)]


def build_csharp(tmp):
    out = Path(tmp) / "csharp-out"
    subprocess.run(["dotnet", "build", str(ROOT / "csharp"), "-c", "Release", "-o", str(out), "-nologo", "-v", "q"], check=True)
    return ["dotnet", str(out / "ProctorioLaunch.dll")]


# The curl wrapper is deliberately minimal: base URL from PROCTORIO_BASE_URL only, no body overrides.
LITE = {"curl"}

# name -> (executables needed, command or a function(tmp) that builds it and returns the command)
LANGS = {
    "python": (["python3"], ["python3", "python/proctorio_launch.py"]),
    "node": (["node"], ["node", "node/proctorio_launch.mjs"]),
    "curl": (["bash", "curl"], ["bash", "curl/launch.sh"]),
    "csharp": (["dotnet"], build_csharp),
    "go": (["go"], build_go),
    "ruby": (["ruby"], ["ruby", "ruby/proctorio_launch.rb"]),
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Mock:
    def __init__(self, tmp):
        self.port = free_port()
        self.log = Path(tmp) / "requests.jsonl"
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_server.py"), "--port", str(self.port),
                                      "--log", str(self.log)], stdout=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("mock did not start")

    def base(self, scenario):
        return "http://127.0.0.1:%d/%s" % (self.port, scenario)

    def reset(self):
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/_reset" % self.port, data=b"", method="POST"))

    def requests(self):
        rows = [json.loads(l) for l in self.log.read_text().splitlines() if l.strip()]
        return [r for r in rows if r["path"] != "/_reset"]

    def stop(self):
        self.proc.terminate()


class Fail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Fail(msg)


def run_case(cmd, mock, scenario, extra_args=(), preset=None, key=KEY, env_extra=None, use_flag=True, timeout=90, lite=False):
    """Run the launcher once against a scenario. Returns (code, stdout, stderr)."""
    mock.reset()
    env = {k: v for k, v in os.environ.items() if not k.startswith("PROCTORIO_")}
    if key is not None:
        env["PROCTORIO_API_KEY"] = key
    extra = list(extra_args)
    if lite:  # no body overrides, and the base URL (also the http:// refusal case) goes in the environment
        for flag in ("--user-id", "--exam-tag", "--expire", "--base-url", "--region"):
            while flag in extra:
                i = extra.index(flag)
                if flag == "--base-url":
                    env["PROCTORIO_BASE_URL"] = extra[i + 1]
                elif flag == "--region":
                    env["PROCTORIO_REGION"] = extra[i + 1]
                del extra[i:i + 2]
    args = list(cmd) + [preset or PRESET] + extra
    if use_flag and scenario:
        if lite:
            env["PROCTORIO_BASE_URL"] = mock.base(scenario)
        else:
            args += ["--base-url", mock.base(scenario)]
    env.update(env_extra or {})
    p = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    check(KEY not in p.stdout + p.stderr, "the API key appeared in the output")
    return p.returncode, p.stdout, p.stderr


def cases(cmd, mock, lite=False):
    preset_body = json.loads(Path(PRESET).read_text())
    run_case = functools.partial(globals()["run_case"], lite=lite)

    def dry_run():
        code, out, err = run_case(cmd, mock, "ok", ["--dry-run"], key=None)
        check(code == 0, "dry run needs no key and exits 0, got %d: %s" % (code, err))
        check("POST " in out and "/v2/candidate/launch" in out, "dry run prints the POST line")
        check("api_key: YOUR_API_KEY" in out, "dry run shows the key as YOUR_API_KEY")
        check(preset_body["launch_url"] in out, "dry run prints the body")
        check(mock.requests() == [], "dry run sent a request")

    def no_key():
        code, out, err = run_case(cmd, mock, "ok", key=None)
        check(code == 2, "missing key exits 2, got %d" % code)
        check("PROCTORIO_API_KEY" in err, "missing key names PROCTORIO_API_KEY")
        check(mock.requests() == [], "missing key still sent a request")

    def http_refused():
        code, out, err = run_case(cmd, mock, None, ["--base-url", "http://example.com"])
        check(code == 2, "plain http to a non-loopback host exits 2, got %d" % code)
        check("http" in err.lower(), "the refusal mentions http")

    def ok_request():
        code, out, err = run_case(cmd, mock, "ok", ["--user-id", "alice-001", "--exam-tag", "my-tag", "--expire", "900"])
        check(code == 0, "ok exits 0, got %d: %s" % (code, err))
        check(out.strip() == URL, "stdout is exactly the URL, got %r" % out)
        reqs = mock.requests()
        check(len(reqs) == 1, "one request expected, saw %d" % len(reqs))
        r = reqs[0]
        check(r["method"] == "POST" and r["path"] == "/ok/v2/candidate/launch", "POST /v2/candidate/launch, got %s %s" % (r["method"], r["path"]))
        check(r["headers"].get("api_key") == KEY, "api_key header")
        check(r["headers"].get("content-type", "").startswith("application/json"), "Content-Type: application/json")
        body = json.loads(r["body"])
        want = preset_body if lite else dict(preset_body, user_id="alice-001", exam_tag="my-tag", expire=900)
        check(body == want, "body is the preset" + ("" if lite else " with user_id, exam_tag and expire replaced"))

    def base_from_env():
        code, out, err = run_case(cmd, mock, None, env_extra={"PROCTORIO_BASE_URL": mock.base("ok")}, use_flag=False)
        check(code == 0 and out.strip() == URL, "PROCTORIO_BASE_URL is honoured (code %d: %s)" % (code, err))

    def reviewer_and_live():
        for ep, preset, path in (("reviewer", "presets/08-reviewer-launch.json", "/ok/v2/reviewer/launch"),
                                 ("live", "presets/09-live-launch.json", "/ok/v2/live/launch")):
            code, out, err = run_case(cmd, mock, "ok", ["--endpoint", ep], preset=preset)
            check(code == 0 and out.strip() == URL, "%s exits 0 with the URL (code %d: %s)" % (ep, code, err))
            check(mock.requests()[0]["path"] == path, "%s posts to %s" % (ep, path))

    def plain_response():
        code, out, err = run_case(cmd, mock, "plain")
        check(code == 0 and out.strip() == URL, "an unquoted URL is accepted (code %d: %s)" % (code, err))

    def weird_response():
        code, out, err = run_case(cmd, mock, "weird")
        check(code == 1, "an unexpected 200 body exits 1, got %d" % code)
        check(URL not in out, "an unexpected 200 body printed a URL")

    def bad_request():
        code, out, err = run_case(cmd, mock, "bad400")
        check(code == 1, "400 exits 1, got %d" % code)
        check("exam_settings.full_screen" in err and "close_tabs is required" in err, "400 lists the field and message")
        check("user_id" in err, "400 lists every problem")
        check(out.strip() == "", "400 prints nothing on stdout")

    def unauthorized():
        code, out, err = run_case(cmd, mock, "unauth2155")
        check(code == 1, "401 exits 1, got %d" % code)
        check("2155" in err, "401 explains code 2155")

    def unauthorized_plain():
        code, out, err = run_case(cmd, mock, "unauth")
        check(code == 1 and "401" in err, "401 without a code still says 401")

    def key_scrubbed():
        code, out, err = run_case(cmd, mock, "echokey")
        check(code == 1, "echoed-key 401 exits 1")
        check(KEY not in out + err, "the key was printed back from the server's response")

    def rate_limited_then_ok():
        code, out, err = run_case(cmd, mock, "rate")
        check(code == 0 and out.strip() == URL, "429 twice, then 200, exits 0 (code %d: %s)" % (code, err))
        check(len(mock.requests()) == 3, "3 requests expected, saw %d" % len(mock.requests()))

    def rate_limited_forever():
        code, out, err = run_case(cmd, mock, "rate-forever")
        check(code == 1 and "429" in err, "429 forever exits 1 and says 429 (code %d)" % code)
        check(len(mock.requests()) == 4, "1 request plus 3 retries expected, saw %d" % len(mock.requests()))

    def redirect_not_followed():
        code, out, err = run_case(cmd, mock, "redirect")
        check(code == 1, "a redirect exits 1, got %d" % code)
        check(all(not r["path"].startswith("/elsewhere") for r in mock.requests()), "the redirect was followed")
        check(len(mock.requests()) == 1, "exactly one request expected")

    def server_error():
        code, out, err = run_case(cmd, mock, "err500")
        check(code == 1 and "500" in err, "500 exits 1 and says 500 (code %d)" % code)

    # The shipped presets carry a placeholder exam host. Sending one as it is would launch an exam nobody can take.
    def placeholder_refused():
        code, out, err = run_case(cmd, mock, "ok", preset=PLACEHOLDER_PRESET)
        check(code == 2, "a preset that still has YOUR-HOST exits 2, got %d: %s" % (code, err))
        check("YOUR-HOST" in err, "the message names the placeholder: %r" % err[:160])
        check(mock.requests() == [], "a preset with the placeholder still sent a request")
        code, out, err = run_case(cmd, mock, "ok", ["--dry-run"], preset=PLACEHOLDER_PRESET, key=None)
        check(code == 0 and "YOUR-HOST" in out, "a dry run still shows the placeholder preset (code %d: %s)" % (code, err))

    def unreadable_preset():
        code, out, err = run_case(cmd, mock, "ok", preset="presets/does-not-exist.json")
        check(code == 2, "a missing preset exits 2, got %d" % code)
        check(mock.requests() == [], "a missing preset still sent a request")

    # There is no default region: a launcher must be told one (or a full base URL) and says so if it is not.
    def region_flag():
        code, out, err = run_case(cmd, mock, None, ["--region", "eu1", "--dry-run"], key=None)
        check(code == 0, "--region eu1 --dry-run exits 0, got %d: %s" % (code, err))
        check("POST https://eu1.proctorapi.com/v2/candidate/launch" in out, "--region eu1 builds https://eu1.proctorapi.com, got %r" % out[:120])
        check(mock.requests() == [], "a dry run with a region sent a request")

    def region_from_env():
        code, out, err = run_case(cmd, mock, None, ["--dry-run"], key=None, env_extra={"PROCTORIO_REGION": "au1"})
        check(code == 0 and "POST https://au1.proctorapi.com/v2/candidate/launch" in out,
              "PROCTORIO_REGION=au1 builds https://au1.proctorapi.com (code %d: %s)" % (code, err))

    def region_is_case_insensitive():
        code, out, err = run_case(cmd, mock, None, ["--region", "UK1", "--dry-run"], key=None)
        check(code == 0 and "POST https://uk1.proctorapi.com/" in out, "--region UK1 is read as uk1 (code %d: %s)" % (code, err))

    def region_flag_beats_env():
        if lite:  # the curl wrapper has no flags, only the environment
            return
        code, out, err = run_case(cmd, mock, None, ["--region", "eu1", "--dry-run"], key=None, env_extra={"PROCTORIO_REGION": "au1"})
        check(code == 0 and "https://eu1.proctorapi.com/" in out and "au1" not in out, "the --region flag beats PROCTORIO_REGION")

    def base_url_beats_region():
        code, out, err = run_case(cmd, mock, "ok", ["--region", "eu1", "--dry-run"], key=None)
        check(code == 0 and ("127.0.0.1:%d/ok/v2/candidate/launch" % mock.port) in out and "eu1" not in out,
              "an explicit base URL beats a region (code %d: %s)" % (code, err))

    def no_region():
        for extra, key in (([], KEY), (["--dry-run"], None)):
            code, out, err = run_case(cmd, mock, None, extra, key=key)
            check(code == 2, "no region and no base URL exits 2, got %d" % code)
            check("region" in err.lower(), "the message says a region is needed: %r" % err[:160])
            check("PROCTORIO_REGION" in err, "the message names PROCTORIO_REGION")
            check(mock.requests() == [] and "proctorapi.com" not in out, "no region still built a URL or sent a request")

    def bad_region():
        for bad in ("us1.proctorapi.com", "https://us1.proctorapi.com", "us", "us1/x"):
            code, out, err = run_case(cmd, mock, None, ["--region", bad, "--dry-run"], key=None)
            check(code == 2, "--region %r exits 2, got %d" % (bad, code))
            check("region" in err.lower(), "--region %r says why" % bad)

    return [(f.__name__, f) for f in (
        region_flag, region_from_env, region_is_case_insensitive, region_flag_beats_env, base_url_beats_region, no_region, bad_region,
        dry_run, no_key, http_refused, ok_request, base_from_env, reviewer_and_live, plain_response,
        weird_response, bad_request, unauthorized, unauthorized_plain, key_scrubbed,
        rate_limited_then_ok, rate_limited_forever, redirect_not_followed, server_error, placeholder_refused, unreadable_preset)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", choices=sorted(LANGS))
    ap.add_argument("--require", action="store_true", help="a missing toolchain is a failure, not a skip")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    global PRESET
    failed, ran, skipped = [], [], []
    with tempfile.TemporaryDirectory() as tmp:
        ready = Path(tmp) / "preset-ready.json"
        ready.write_text((ROOT / PLACEHOLDER_PRESET).read_text().replace("YOUR-HOST.example.com", "exam.example"))
        PRESET = str(ready)
        mock = Mock(tmp)
        try:
            for name in args.only or LANGS:
                needs, cmd = LANGS[name]
                missing = [n for n in needs if not shutil.which(n)]
                if missing:
                    (failed if args.require else skipped).append(name)
                    print("%-7s %s (%s not installed)" % (name, "FAIL" if args.require else "skip", ", ".join(missing)))
                    continue
                try:
                    if callable(cmd):
                        cmd = cmd(tmp)
                except subprocess.CalledProcessError as exc:
                    failed.append(name)
                    print("%-7s FAIL  build failed: %s" % (name, exc))
                    continue
                bad = 0
                for case_name, fn in cases(cmd, mock, name in LITE):
                    try:
                        fn()
                        if args.verbose:
                            print("  ok   %s" % case_name)
                    except Fail as exc:
                        bad += 1
                        print("  FAIL %s %s: %s" % (name, case_name, exc))
                    except subprocess.TimeoutExpired:
                        bad += 1
                        print("  FAIL %s %s: timed out" % (name, case_name))
                total = len(cases(cmd, mock, name in LITE))
                print("%-7s %s  %d/%d cases" % (name, "ok  " if not bad else "FAIL", total - bad, total))
                (failed if bad else ran).append(name)
        finally:
            mock.stop()
    print("\npassed: %s | failed: %s | skipped: %s" % (", ".join(ran) or "-", ", ".join(failed) or "-", ", ".join(skipped) or "-"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
