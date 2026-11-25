#!/usr/bin/env bash
# launch.sh - minimal curl wrapper: send a preset to the Proctorio API and print the URL.
#
#   export PROCTORIO_API_KEY=...        # supplied to you separately
#   export PROCTORIO_REGION=us1         # the region code your Proctorio contact gave you
#   bash curl/launch.sh presets/01-lockdown-only.json
#   bash curl/launch.sh presets/08-reviewer-launch.json --endpoint reviewer
#   bash curl/launch.sh presets/01-lockdown-only.json --dry-run
#
# The file is sent exactly as it is (no offline checks, no overrides: use
# python/proctorio_launch.py for those). The host comes from the environment: PROCTORIO_REGION, a region code such as
# us1 or eu1 (there is no default; the host is https://CODE.proctorapi.com), or a full PROCTORIO_BASE_URL, which wins.
# Success: only the URL goes to stdout. Exit 0 ok / 1 API or network error / 2 refused locally.
# The key is passed to curl through a pipe (not on the command line) and is never printed.
set -euo pipefail

preset=""; endpoint="candidate"; dry=0
while [ $# -gt 0 ]; do
  case "$1" in
    --endpoint) [ $# -ge 2 ] || { echo "launch.sh: --endpoint needs a value" >&2; exit 2; }; endpoint="$2"; shift 2 ;;
    --dry-run) dry=1; shift ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "launch.sh: unknown option $1" >&2; exit 2 ;;
    *) preset="$1"; shift ;;
  esac
done
case "$endpoint" in candidate|reviewer|live) ;; *) echo "launch.sh: --endpoint must be candidate, reviewer or live" >&2; exit 2 ;; esac
[ -n "$preset" ] && [ -r "$preset" ] || { echo "launch.sh: give a readable preset file, e.g. presets/01-lockdown-only.json" >&2; exit 2; }

if [ -n "${PROCTORIO_BASE_URL:-}" ]; then
  base="${PROCTORIO_BASE_URL%/}"
else
  region="$(printf '%s' "${PROCTORIO_REGION:-}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
  if [ -z "$region" ]; then
    echo "No region given. Set PROCTORIO_REGION (for example us1 or eu1) to the region code your Proctorio contact gave you; the regions are listed at https://proctorio.com/developers." >&2; exit 2
  fi
  printf '%s' "$region" | grep -Eq '^[a-z]{2,3}[0-9]{1,2}$' || {
    echo "PROCTORIO_REGION must be a region code such as us1 or eu1, not a host name or URL (got '${PROCTORIO_REGION}'). Use PROCTORIO_BASE_URL for a full URL." >&2; exit 2; }
  base="https://$region.proctorapi.com"
fi
url="$base/v2/$endpoint/launch"
case "$endpoint" in candidate) label="Candidate URL" ;; reviewer) label="Reviewer URL" ;; live) label="Proctor URL" ;; esac

if [ "$dry" = 1 ]; then
  echo "DRY RUN: nothing was sent." >&2; echo >&2
  printf 'POST %s\napi_key: YOUR_API_KEY\nContent-Type: application/json\n\n' "$url"; cat "$preset"; exit 0
fi

if grep -qi 'YOUR-HOST' "$preset"; then
  echo "$preset still contains the placeholder host YOUR-HOST. Copy the preset and replace those URLs with your own exam pages (see README.md), or use --dry-run to look at the request as it is. Nothing was sent." >&2; exit 2
fi

key="${PROCTORIO_API_KEY:-}"
if [ -z "$key" ]; then
  echo "PROCTORIO_API_KEY is not set. Set it in your shell first (your Proctorio contact supplies the key separately):" >&2
  echo "  export PROCTORIO_API_KEY=..." >&2; echo "Use --dry-run to look at the request without a key." >&2; exit 2
fi
case "$base" in
  http://127.0.0.1*|http://localhost*|http://\[::1\]*|https://*) ;;
  *) echo "launch.sh: refusing to send the api_key over plain http:// (use an https:// PROCTORIO_BASE_URL)" >&2; exit 2 ;;
esac

hdr="$(mktemp)"; resp="$(mktemp)"; trap 'rm -f "$hdr" "$resp"' EXIT
scrub() { local t; t="$(cat)"; printf '%s\n' "${t//"$key"/[redacted]}"; }

attempt=0
while :; do
  code="$(curl -sS --max-time 30 -o "$resp" -D "$hdr" -w '%{http_code}' -X POST \
    -H @<(printf 'api_key: %s\n' "$key") -H 'Content-Type: application/json' -H 'Accept: application/json' \
    -H 'User-Agent: proctorio-quickstart/1.0 (curl)' --data-binary @"$preset" "$url")" \
    || { echo "Could not reach $base" >&2; exit 1; }
  [ "$code" = 429 ] || break
  if [ "$attempt" -ge 3 ]; then echo "429 Too Many Requests: still rate limited after 3 retries. Wait a bit and try again." >&2; exit 1; fi
  wait_s="$(awk 'tolower($1)=="retry-after:" {gsub(/\r/,"",$2); print $2}' "$hdr" | tail -1)"
  case "$wait_s" in ''|*[!0-9]*) wait_s=$((1 << attempt)) ;; esac
  if [ "$wait_s" -gt 120 ]; then echo "429 Too Many Requests: Retry-After is $wait_s s, longer than the 120 s this script will wait. Try again later." >&2; exit 1; fi
  attempt=$((attempt + 1))
  echo "429 Too Many Requests. Waiting $wait_s s before retry $attempt of 3." >&2
  sleep "$wait_s"
done

case "$code" in
  200)
    # The body is a JSON string. Decode it properly (python3 or jq) or, failing that, undo the common escapes.
    value=""
    if command -v python3 >/dev/null 2>&1; then
      value="$(python3 -c 'import json,sys; v=json.load(sys.stdin); sys.exit(1) if not isinstance(v,str) or not v else print(v)' < "$resp" 2>/dev/null)" || value=""
    fi
    if [ -z "$value" ] && command -v jq >/dev/null 2>&1; then
      value="$(jq -er 'strings' < "$resp" 2>/dev/null)" || value=""
    fi
    if [ -z "$value" ] && [ "$(head -c1 "$resp")" = '"' ]; then
      value="$(sed -e 's/^[[:space:]]*"//' -e 's/"[[:space:]]*$//' -e 's#\\/#/#g' -e 's/\\u0026/\&/g' -e 's/\\u002[Bb]/+/g' -e 's/\\u003[Dd]/=/g' "$resp")"
    fi
    if [ -z "$value" ] && grep -Eq '^[[:space:]]*https?://[^[:space:]]+[[:space:]]*$' "$resp"; then
      value="$(tr -d '[:space:]' < "$resp")"   # an unquoted URL is fine too
    fi
    if [ -z "$value" ]; then echo "200 OK, but the response was not the documented JSON string:" >&2; scrub < "$resp" >&2; exit 1; fi
    echo "200 OK. $label:" >&2; echo "$value" ;;
  400)
    echo "400 Bad Request: Proctorio rejected the request body:" >&2
    pretty=""
    if command -v python3 >/dev/null 2>&1; then
      pretty="$(python3 -c '
import json,sys
for i,x in enumerate(json.load(sys.stdin),1): print("  %d. %s: %s" % (i, ", ".join(x.get("memberNames") or ["(no field named)"]), x.get("errorMessage","")))
' < "$resp" 2>/dev/null)" || pretty=""
    fi
    if [ -n "$pretty" ]; then printf '%s\n' "$pretty" | scrub >&2; else scrub < "$resp" >&2; fi
    exit 1 ;;
  401)
    found="$(grep -Eo '[0-9]+' "$resp" | grep -E '^(2154|2155|2655)$' | sort -u || true)"
    if [ -z "$found" ]; then
      echo "401 Unauthorized. No documented code in the response (2154 account not active, 2155 incorrect region, 2655 invalid api_key)." >&2
      echo "  Most likely the key is wrong or missing: check PROCTORIO_API_KEY." >&2
    fi
    for c in $found; do
      case "$c" in
        2154) echo "401 Unauthorized: error 2154, account not active. Contact your Proctorio account manager." >&2 ;;
        2155) echo "401 Unauthorized: error 2155, incorrect region. This key belongs to a different region than the one in use. Use the region code your Proctorio contact gave you (PROCTORIO_REGION)." >&2 ;;
        2655) echo "401 Unauthorized: error 2655, invalid api_key. Check PROCTORIO_API_KEY: no quotes, no spaces, no line break at the end." >&2 ;;
      esac
    done
    exit 1 ;;
  3??) echo "HTTP $code: the server redirected. Not following it (the api_key would go along). Check PROCTORIO_REGION or PROCTORIO_BASE_URL." >&2; exit 1 ;;
  *) echo "HTTP $code: unexpected response." >&2; scrub < "$resp" >&2; exit 1 ;;
esac
