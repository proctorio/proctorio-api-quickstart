# Proctorio API Quickstart

Launch a Proctorio exam from your own code. This repo has a working launcher in six languages, nine ready-made request bodies, a Postman collection, an offline checker that catches the usual mistakes before you send anything, and a brief that gets an AI assistant writing correct requests for you.

This quickstart uses the public API description (`https://{region}.proctorapi.com/swagger.json`, v2.0.150) and the [developer docs](https://proctorio.com/developers). There is no key in this repo, and nothing here sends a request until you give it one.

## Use it with an AI assistant

For a lot of people this is all they need. [`docs/llm-handoff.md`](docs/llm-handoff.md) is a brief for ChatGPT, Claude, Copilot or any similar assistant. Paste it in first, then ask for what you want in your own language:

- "Write a Candidate Launch request body with lockdown (full screen, one monitor, no other tabs) plus webcam recording and webcam verification, for user_id `jdoe-001`. List every dependency you added, then give me the curl command."
- "Write a C# method that takes a user id and an exam tag, calls `/v2/candidate/launch` and returns the Candidate URL. Read the key from `PROCTORIO_API_KEY`. On 400 print every error, on 401 explain the codes, on 429 wait for Retry-After and retry at most 3 times."
- "My exam is served from these URLs: (paste them). Write `launch_url`, `exam_start`, `exam_take` and `exam_end` for them, and test each pattern against my URLs."

Tell it your [region code](#your-region): the API host depends on it and there is no default. Run whatever it writes through `python3 python/check_request.py my-body.json` before you send it. In chats, use the placeholder `YOUR_API_KEY` and never paste your real key.

## Your region

The API is regional. The host is `https://{region}.proctorapi.com`, and a key only works in its own region: any other region rejects it with error `2155`. There is no default, so every launcher asks you for one. Use the region code your Proctorio contact gave you.

| Code | Region | Code | Region |
|---|---|---|---|
| `us1` | United States | `uk1` | United Kingdom |
| `eu1` | Europe | `de1` | Germany |
| `ca1` | Canada | `au1` | Australia |
| `jp1` | Japan | `sg1` | Singapore |
| `in1` | India | `sa1` | South Africa |

That is the list in the region selector on [proctorio.com/developers](https://proctorio.com/developers). Pass your code with `--region eu1`, or set it once for every launcher:

```sh
export PROCTORIO_REGION=eu1
```

The examples below use `us1`. Replace it with yours.

## Try it in a minute, no key needed

```sh
git clone https://github.com/proctorio/proctorio-api-quickstart.git
cd proctorio-api-quickstart
export PROCTORIO_REGION=us1        # your region code

# 1. See the exact request a launch would send (the key is shown as YOUR_API_KEY, nothing leaves your machine)
python3 python/proctorio_launch.py presets/01-lockdown-only.json --user-id alice-001 --dry-run

# 2. Check any request body against the public spec, offline
python3 python/check_request.py presets/*.json
```

The dry run prints this:

```
POST https://us1.proctorapi.com/v2/candidate/launch
api_key: YOUR_API_KEY
Content-Type: application/json

{
  "launch_url": "https://YOUR-HOST.example.com/exam/start",
  "exam_start": "https://YOUR-HOST.example.com/exam/start",
  "exam_take": "https://YOUR-HOST.example.com/exam/take.*",
  "exam_end": "https://YOUR-HOST.example.com/exam/submitted.*",
  "user_id": "alice-001",
  "exam_tag": "quickstart-exam",
  "exam_settings": {
    "full_screen": 1,
    "close_tabs": true,
    "one_screen": true,
    "tabs": 1,
    "disable_clipboard": true,
    "disable_right_click": true,
    "disable_printing": true,
    "block_downloads": true
  }
}
```

## Point a preset at your exam

A launch sends four URLs that tell Proctorio where your exam is: `launch_url` and `exam_start` (where the test taker lands), `exam_take` (a pattern for the pages during the exam) and `exam_end` (a pattern for your submitted page). The presets carry placeholders, so copy one and replace `YOUR-HOST.example.com` with the host that serves your exam, and the paths if yours differ:

```sh
cp presets/01-lockdown-only.json my-launch.json
# edit the four URLs in my-launch.json
python3 python/check_request.py my-launch.json
```

The launchers refuse to send a body that still contains `YOUR-HOST` (a dry run still shows it). The patterns are regular expressions; the field descriptions in the public spec explain how Proctorio matches them.

## Launch for real

Your Proctorio contact supplies an API key. Put it in your shell, never in a file, a chat or an AI assistant:

```sh
export PROCTORIO_API_KEY='paste-your-key-here'
python3 python/proctorio_launch.py my-launch.json --user-id alice-001
```

The Candidate URL is printed on its own line. Open it in Chrome as the test taker. Status lines go to stderr, so `URL=$(python3 python/proctorio_launch.py ...)` works in a script.

## Pick your language

Run every command from the repo root, with `PROCTORIO_REGION` and `PROCTORIO_API_KEY` set. All six take the same arguments and behave the same way (see [What every launcher does](#what-every-launcher-does)).

| Language | Folder | Run it | Needs |
|---|---|---|---|
| Python | [`python/`](python) | `python3 python/proctorio_launch.py presets/01-lockdown-only.json` | Python 3.9+, standard library only |
| Node.js | [`node/`](node) | `node node/proctorio_launch.mjs presets/01-lockdown-only.json` | Node 18+ |
| C# | [`csharp/`](csharp) | `dotnet run --project csharp -- presets/01-lockdown-only.json` | .NET 8+ |
| Go | [`go/`](go) | `(cd go && go run . ../presets/01-lockdown-only.json)` | Go 1.21+ |
| Ruby | [`ruby/`](ruby) | `ruby ruby/proctorio_launch.rb presets/01-lockdown-only.json` | Ruby 2.6+ |
| curl | [`curl/`](curl) | `bash curl/launch.sh presets/01-lockdown-only.json` | bash and curl |

Each launcher is one file you can read top to bottom and lift into your own code. The `curl` one is deliberately minimal: it sends the file as it is, takes the region and base URL from the environment only, and has no `--user-id`, `--exam-tag`, `--expire`, `--region` or `--base-url` options.

Arguments (all languages except curl): `PRESET [--user-id ID] [--exam-tag TAG] [--expire SECONDS] [--endpoint candidate|reviewer|live] [--region CODE] [--base-url URL] [--dry-run]`. Candidate links can last up to 18000 seconds, reviewer and live links up to 3600.

## The presets

Nine request bodies. The candidate ones (01 to 07) carry a placeholder exam host, `YOUR-HOST.example.com`: copy one and put your own exam pages in it (see [Point a preset at your exam](#point-a-preset-at-your-exam)).

| File | What it turns on |
|---|---|
| [`01-lockdown-only.json`](presets/01-lockdown-only.json) | Lockdown only: full screen, one screen, one tab, no clipboard, right click, printing or downloads. No recording. |
| [`02-lockdown-extension-allowlist.json`](presets/02-lockdown-extension-allowlist.json) | Lockdown with all other extensions disabled except the ones on your allowlist. Also replace the `extension_allowlist_url` placeholder host with a URL you host. |
| [`03-lockdown-plus-web-history.json`](presets/03-lockdown-plus-web-history.json) | Lockdown plus a record of the test taker's web traffic. |
| [`04-lockdown-plus-video.json`](presets/04-lockdown-plus-video.json) | Lockdown plus webcam recording and webcam verification. |
| [`05-recorded-full.json`](presets/05-recorded-full.json) | Webcam, audio and screen recording, verification, ID check and a desk recording. |
| [`06-companion-app-advanced.json`](presets/06-companion-app-advanced.json) | Lockdown plus the Advanced Security settings, which need the Secure Companion App on the test taker's computer. |
| [`07-live-proctor.json`](presets/07-live-proctor.json) | Recording with live proctoring on. |
| [`08-reviewer-launch.json`](presets/08-reviewer-launch.json) | A reviewer link for a recorded attempt. Use `--endpoint reviewer`. |
| [`09-live-launch.json`](presets/09-live-launch.json) | A live proctor link. Use `--endpoint live`. |

Presets 01 to 07 are candidate launches, so they need no `--endpoint`.

## Check a request before you send it

Keep [launch-fields.json](python/launch-fields.json) beside `python/check_request.py`. The checker needs no key, no network and no installs. It prints `OK` or a numbered list of problems, and it works on a body written in any language:

```
$ python3 python/check_request.py my-request.json
FAIL my-request.json (candidate launch body): 2 problems
  1. user_id "alice 001" has characters that are not allowed (space). Use letters, digits and hyphens only.
  2. exam_settings.full_screen 1 needs exam_settings.close_tabs: true, but close_tabs is false.
```

Every rule comes from the public spec or developer docs, and the wording it quotes is next to the rule in the source. It is a convenience, not Proctorio's validator: a body that passes can still be rejected by the API, and the API's answer wins. The Python launcher runs the check before it sends. The other launchers send the body as it is and show the API's own answer.

## What every launcher does

- Reads the key only from the `PROCTORIO_API_KEY` environment variable. It never prints it, never writes it to a file and removes it from anything the server sends back.
- Sends `POST https://{region}.proctorapi.com/v2/<candidate|reviewer|live>/launch` with the header `api_key`. The region comes from `--region`, else `PROCTORIO_REGION`. There is no default: with no region, the launcher stops with a message and sends nothing, and that includes `--dry-run`, which prints the URL.
- Takes `--base-url` (or `PROCTORIO_BASE_URL`) as a full URL instead of a region, for a proxy or a test server. It wins over the region.
- Refuses to send the key over plain `http://` unless the host is `127.0.0.1`, `localhost` or `::1`.
- Never follows a redirect, because the key would go along.
- Retries a `429` up to three times, waiting the `Retry-After` header (or 1, 2 and 4 seconds), and gives up if asked to wait more than two minutes.
- Refuses to send a body that still contains the placeholder host `YOUR-HOST`, and says so (exit `2`). `--dry-run` shows the exact request and sends nothing, placeholder or not.
- Exit codes: `0` success or dry run, `1` the API or the network said no, `2` refused locally (bad arguments, no region, no key, bad preset).

## When the API says no

| Status | What you see |
|---|---|
| `400` | Every problem the API found, one per line: `1. exam_settings.full_screen: close_tabs is required ...` |
| `401` | The documented code explained: `2154` account not active, `2155` incorrect region (your key belongs to a different region than the one in use), `2655` invalid key (no quotes, spaces or trailing line break). |
| `429` | Waits and retries, then tells you if it still can't get through. |
| `5xx` | A Proctorio server error. The public docs suggest retrying with exponential backoff. |

## Postman

Import both files from [`postman/`](postman), select the environment, set `region` to your region code and `exam_host` to the host that serves your exam, paste your key into `api_key` and run the folder "1. Candidate launch". The key ships empty, and every request stops with a message until the region is set (and, for the candidate requests, the exam host). The collection's `extension_allowlist_url` has the same `YOUR-HOST.example.com` placeholder as preset 02.

## Tests

The launchers are tested against a local stand-in for the API, so no key and no network are needed:

```sh
python3 tests/run_tests.py            # every language whose toolchain is installed
python3 tests/run_tests.py --only go ruby
```

Each launcher passes the same 25 cases: dry run, missing key, plain-http refusal, request shape and body overrides, region from a flag and from the environment, the flag beating the environment, an explicit base URL beating a region, no region and a malformed region, reviewer and live paths, unquoted and unexpected `200` bodies, `400`, `401` with and without a code, a server that echoes the key back, `429` then success, `429` forever, a redirect, a `500`, a preset that still has the placeholder host, and a preset that doesn't exist.

## Licence

Free to use, copy and modify under the [Proctorio Source-Available License 1.0](LICENCE), provided as is. It does not extend to anyone who competes with Proctorio, so this is source-available rather than open source. The API itself is described in the public spec (`https://{region}.proctorapi.com/swagger.json`) and the [developer docs](https://proctorio.com/developers). For credentials, regions and anything else about your account, talk to your Proctorio contact.
