#!/usr/bin/env node
// proctorio_launch.mjs - send a launch request body to the Proctorio API and print the URL.
// Node 18+ (global fetch), no dependencies. Same flags and behaviour as proctorio_launch.py,
// with one difference: this version does NOT run the offline checks (see --help).

import { readFileSync } from "node:fs";

const REGION_RE = /^[a-z]{2,3}[0-9]{1,2}$/;
const PATHS = {
  candidate: "/v2/candidate/launch",
  reviewer: "/v2/reviewer/launch",
  live: "/v2/live/launch",
};
const URL_NAMES = { candidate: "Candidate URL", reviewer: "Reviewer URL", live: "Proctor URL" };
const MAX_RETRIES = 3; // 429 retries (4 requests at most)
const MAX_WAIT_SECONDS = 120; // longest Retry-After this tool will sleep for
const TIMEOUT_MS = 30000;
const USER_AGENT = "proctorio-quickstart/1.0 (node)";
const LOOPBACK = ["127.0.0.1", "localhost", "[::1]", "::1"];

// Public docs, Error Handling: "401 Error Codes".
const CODES_401 = {
  2154: ["account not active", "Your Proctorio account is not active. Contact your Proctorio account manager."],
  2155: [
    "incorrect region",
    "This key belongs to a different region than the one in use. Use the region code your Proctorio " +
      "contact gave you (--region, or PROCTORIO_REGION).",
  ],
  2655: [
    "invalid api_key",
    "The key was not accepted. Check the value of PROCTORIO_API_KEY: no quotes, no spaces, no line break at the end.",
  ],
};

const HELP = `proctorio_launch.mjs - send a launch request body to the Proctorio API and print the URL.

Usage:
  export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
  export PROCTORIO_REGION=us1             # the region code your Proctorio contact gave you
  node node/proctorio_launch.mjs presets/01-lockdown-only.json --dry-run
  node node/proctorio_launch.mjs presets/01-lockdown-only.json --user-id alice-001
  node node/proctorio_launch.mjs presets/08-reviewer-launch.json --endpoint reviewer --region us1

Options:
  --user-id ID      replace user_id in the body (letters, digits, hyphens)
  --exam-tag TAG    replace exam_tag in the body
  --expire N        set expire (seconds; candidate max 18000, reviewer/live max 3600)
  --endpoint E      candidate (default), reviewer or live
  --region CODE     your region code, such as us1 or eu1 (or the PROCTORIO_REGION environment variable);
                    there is no default, the API host is https://CODE.proctorapi.com
  --base-url URL    a full URL instead of a region, for a proxy or a test server
                    (or the PROCTORIO_BASE_URL environment variable); wins over --region
  --dry-run         print the exact request (key shown as YOUR_API_KEY) and send nothing
  --no-check        accepted for compatibility with proctorio_launch.py; has no effect here
  -h, --help        this text

IMPORTANT: this Node version does NOT run the offline checks (required fields, dependency
rules such as full_screen needing close_tabs). It sends the body as it is and shows the
API's own answer. To check a body first, run:
  python3 python/check_request.py presets/01-lockdown-only.json
(proctorio_launch.py runs that check automatically before sending.)

Output: on success the URL is the only thing printed on stdout (status lines go to stderr).
Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally.
The key is read only from PROCTORIO_API_KEY, never printed, and scrubbed from server text.`;

const out = (t = "") => process.stdout.write(t + "\n");
const err = (t = "") => process.stderr.write(t + "\n");

// The API base URL, or null (after saying why) when there is no usable region.
// Order: --base-url, --region, PROCTORIO_BASE_URL, PROCTORIO_REGION. There is no default region.
function resolveBaseUrl(opts) {
  if (opts.baseUrl) return opts.baseUrl;
  let region = opts.region;
  let source = "--region";
  if (region === undefined) {
    if (process.env.PROCTORIO_BASE_URL) return process.env.PROCTORIO_BASE_URL;
    region = process.env.PROCTORIO_REGION;
    source = "PROCTORIO_REGION";
  }
  if (!region || !region.trim()) {
    err(
      "No region given. Pass --region (for example us1 or eu1) or set PROCTORIO_REGION. " +
        "Use the region code your Proctorio contact gave you; the regions are listed at https://proctorio.com/developers.",
    );
    return null;
  }
  const code = region.trim().toLowerCase();
  if (!REGION_RE.test(code)) {
    err(`${source} must be a region code such as us1 or eu1, not a host name or URL (got '${region.trim()}'). Use --base-url for a full URL.`);
    return null;
  }
  return `https://${code}.proctorapi.com`;
}

function parseArgs(argv) {
  const opts = { endpoint: "candidate", baseUrl: undefined, region: undefined, dryRun: false, noCheck: false };
  const valueFlags = {
    "--user-id": "userId",
    "--exam-tag": "examTag",
    "--expire": "expire",
    "--endpoint": "endpoint",
    "--base-url": "baseUrl",
    "--region": "region",
  };
  const positional = [];
  for (let i = 0; i < argv.length; i++) {
    let a = argv[i];
    let inline;
    const eq = a.indexOf("=");
    if (a.startsWith("--") && eq > 0) {
      inline = a.slice(eq + 1);
      a = a.slice(0, eq);
    }
    if (a === "-h" || a === "--help") opts.help = true;
    else if (a === "--dry-run") opts.dryRun = true;
    else if (a === "--no-check") opts.noCheck = true;
    else if (a in valueFlags) {
      const v = inline !== undefined ? inline : argv[++i];
      if (v === undefined) return { error: `${a} needs a value` };
      opts[valueFlags[a]] = v;
    } else if (a.startsWith("-")) return { error: `unknown option ${a}` };
    else positional.push(a);
  }
  opts.preset = positional[0];
  if (positional.length > 1) return { error: "only one preset file is accepted" };
  return { opts };
}

function parseRetryAfter(value, attempt) {
  if (value) {
    const v = value.trim();
    if (/^\d+$/.test(v)) return [parseInt(v, 10), "Retry-After header"];
    const when = Date.parse(v);
    if (!Number.isNaN(when)) return [Math.max(0, Math.ceil((when - Date.now()) / 1000)), "Retry-After header"];
  }
  return [2 ** attempt, "no usable Retry-After header, using backoff"];
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function showBody(text, scrub, limit = 1500) {
  let t = scrub(text).trim();
  if (t.length > limit) t = t.slice(0, limit) + " ...[truncated]";
  return t;
}

function handle400(text, scrub) {
  let items = null;
  try {
    items = JSON.parse(text);
  } catch {
    /* not JSON */
  }
  if (Array.isArray(items) && items.length && items.every((i) => i && typeof i === "object")) {
    const n = items.length;
    err(`400 Bad Request: Proctorio rejected the request body (${n} problem${n === 1 ? "" : "s"}):`);
    items.forEach((item, idx) => {
      let names = item.memberNames || [];
      if (!Array.isArray(names)) names = [names];
      const field = names.map((x) => scrub(String(x))).join(", ") || "(no field named)";
      err(`  ${idx + 1}. ${field}: ${scrub(String(item.errorMessage ?? ""))}`);
    });
    return;
  }
  err("400 Bad Request. The response was not the documented list of validation errors:");
  err(showBody(text, scrub) || "(empty response)");
}

function handle401(text, scrub) {
  const codes = [];
  for (const m of text.matchAll(/(?<!\d)(2154|2155|2655)(?!\d)/g)) if (!codes.includes(m[1])) codes.push(m[1]);
  if (codes.length) {
    for (const c of codes) {
      err(`401 Unauthorized: error ${c}, ${CODES_401[c][0]}.`);
      err("  " + CODES_401[c][1]);
    }
    return;
  }
  err("401 Unauthorized. The response did not include one of the documented codes:");
  for (const [c, [short]] of Object.entries(CODES_401)) err(`  ${c}  ${short}`);
  err("  Most likely the key is wrong or missing: check PROCTORIO_API_KEY.");
  const body = showBody(text, scrub);
  if (body) err("Response body: " + body);
}

async function main() {
  const parsed = parseArgs(process.argv.slice(2));
  if (parsed.error) {
    err(`proctorio_launch.mjs: ${parsed.error}`);
    err("Run with --help for usage.");
    return 2;
  }
  const opts = parsed.opts;
  if (opts.help) {
    out(HELP);
    return 0;
  }
  if (!opts.preset) {
    err("proctorio_launch.mjs: a preset file is required, e.g. presets/01-lockdown-only.json");
    err("Run with --help for usage.");
    return 2;
  }
  if (!(opts.endpoint in PATHS)) {
    err(`--endpoint must be one of: ${Object.keys(PATHS).join(", ")}`);
    return 2;
  }

  let body;
  try {
    body = JSON.parse(readFileSync(opts.preset, "utf8"));
  } catch (e) {
    err(`Cannot use ${opts.preset}: ${e.code === "ENOENT" ? "file not found" : e.message}`);
    return 2;
  }
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    err(`${opts.preset} must contain a JSON object.`);
    return 2;
  }
  if (opts.userId !== undefined) body.user_id = opts.userId;
  if (opts.examTag !== undefined) body.exam_tag = opts.examTag;
  if (opts.expire !== undefined) {
    if (!/^-?\d+$/.test(opts.expire)) {
      err(`--expire must be a whole number of seconds, got ${JSON.stringify(opts.expire)}`);
      return 2;
    }
    body.expire = parseInt(opts.expire, 10);
  }

  const baseArg = resolveBaseUrl(opts);
  if (baseArg === null) return 2;
  let base;
  try {
    base = new URL(baseArg);
    if (!["http:", "https:"].includes(base.protocol)) throw new Error("scheme");
  } catch {
    err(`--base-url must look like https://host (got ${JSON.stringify(baseArg)}).`);
    return 2;
  }
  const baseText = baseArg.replace(/\/+$/, "");
  const url = baseText + PATHS[opts.endpoint];
  const bodyText = JSON.stringify(body, null, 2);

  if (opts.dryRun) {
    err("DRY RUN: nothing was sent.");
    err();
    out(`POST ${url}\napi_key: YOUR_API_KEY\nContent-Type: application/json\n\n${bodyText}`);
    return 0;
  }

  if (/YOUR-HOST/i.test(bodyText)) {
    err(`${opts.preset} still contains the placeholder host YOUR-HOST. Copy the preset and replace those URLs with your own exam pages ` +
      "(see README.md), or use --dry-run to look at the request as it is. Nothing was sent.");
    return 2;
  }

  const key = (process.env.PROCTORIO_API_KEY || "").trim();
  if (!key) {
    err("PROCTORIO_API_KEY is not set.");
    err("Set it in your shell first (your Proctorio contact supplies the key separately):");
    err("  export PROCTORIO_API_KEY=...");
    err("Use --dry-run to look at the request without a key.");
    return 2;
  }
  if (/[\x00-\x20\x7f-\uffff]/.test(key)) {
    err("PROCTORIO_API_KEY contains spaces, a line break or non-ASCII characters; check how it was copied.");
    return 2;
  }
  if (base.protocol === "http:" && !LOOPBACK.includes(base.hostname)) {
    err(`Refusing to send the api_key over plain http:// to ${base.hostname}. Use an https:// base URL.`);
    return 2;
  }
  const scrub = (t) => String(t).split(key).join("[redacted]");

  let attempt = 0;
  let res, text;
  for (;;) {
    try {
      res = await fetch(url, {
        method: "POST",
        redirect: "manual", // never follow: the api_key header would go along
        signal: AbortSignal.timeout(TIMEOUT_MS),
        headers: {
          api_key: key,
          "Content-Type": "application/json",
          Accept: "application/json",
          "User-Agent": USER_AGENT,
        },
        body: bodyText,
      });
      text = await res.text();
    } catch (e) {
      const why = (e.cause && (e.cause.code || e.cause.message)) || e.message;
      err(`Could not reach ${baseText}: ${scrub(why)}`);
      return 1;
    }
    if (res.status === 429) {
      if (attempt >= MAX_RETRIES) {
        err(`429 Too Many Requests: still rate limited after ${MAX_RETRIES} retries. Wait a bit and try again.`);
        return 1;
      }
      const [wait, why] = parseRetryAfter(res.headers.get("retry-after"), attempt);
      if (wait > MAX_WAIT_SECONDS) {
        err(`429 Too Many Requests: Retry-After is ${wait} s, longer than the ${MAX_WAIT_SECONDS} s this tool will wait. Try again later.`);
        return 1;
      }
      attempt += 1;
      err(`429 Too Many Requests. Waiting ${wait} s before retry ${attempt} of ${MAX_RETRIES} (${why}).`);
      await sleep(wait * 1000);
      continue;
    }
    break;
  }

  const status = res.status;
  if (status === 200) {
    let value = null;
    try {
      value = JSON.parse(text);
    } catch {
      /* not JSON */
    }
    if (typeof value === "string" && value) {
      err(`200 OK. ${URL_NAMES[opts.endpoint]}:`);
      out(value);
      return 0;
    }
    if (value === null && /^https?:\/\/\S+$/.test(text.trim())) {
      err(`200 OK. ${URL_NAMES[opts.endpoint]} (the response was not JSON-quoted):`);
      out(text.trim());
      return 0;
    }
    err("200 OK, but the response was not the documented JSON string:");
    err(showBody(text, scrub) || "(empty response)");
    return 1;
  }
  if (status === 400) handle400(text, scrub);
  else if (status === 401) handle401(text, scrub);
  else if (status >= 300 && status < 400) {
    err(`HTTP ${status}: the server redirected to ${scrub(res.headers.get("location") || "an unknown address")}. Not following it (the api_key would go along).`);
    err("Check --base-url.");
  } else if (status >= 500) {
    err(`HTTP ${status}: Proctorio server error. The public docs suggest retrying with exponential backoff.`);
    const b = showBody(text, scrub);
    if (b) err(b);
  } else {
    err(`HTTP ${status}: unexpected response.`);
    const b = showBody(text, scrub);
    if (b) err(b);
  }
  return 1;
}

main().then(
  (code) => {
    process.exitCode = code;
  },
  (e) => {
    err(`Unexpected error: ${e && e.message ? e.message : e}`);
    process.exitCode = 1;
  },
);
