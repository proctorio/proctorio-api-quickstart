# Proctorio API: brief for your LLM

Use this file to get an AI assistant (ChatGPT, Claude, Copilot or similar) to write correct Proctorio launch requests and client code for you.

This brief follows the public API spec (`https://{region}.proctorapi.com/swagger.json`, version 2.0.150) and the [developer docs](https://proctorio.com/developers). Where they differ, use the API spec. Your key is supplied to you separately: never paste it into an LLM or a chat. Use the placeholder `YOUR_API_KEY`.

## How to ask your LLM

1. Paste everything below the line into the assistant first (or attach this file).
2. Then ask for what you want. Three examples:

   **A. A request body.** "Using the brief, write a Candidate Launch request body for my exam (use the placeholder host in the brief until I give you my real URLs) with lockdown (full screen, one monitor, no other tabs) plus webcam recording and webcam verification, for user_id `jdoe-001`. List every dependency you had to add, then give me the curl command with YOUR_API_KEY."

   **B. Client code.** "Write a C# method (or Python, or Node) that takes a user id and an exam tag, calls /v2/candidate/launch and returns the Candidate URL. Read the key from the PROCTORIO_API_KEY environment variable. On 400 print every memberNames and errorMessage, on 401 explain codes 2154, 2155 and 2655, on 429 wait for the Retry-After header and retry at most 3 times."

   **C. Your own exam pages.** "My exam is served from these URLs: [paste your start, question and submit URLs]. Write launch_url, exam_start, exam_take and exam_end for them, test each pattern against my URLs, and tell me whether I need the postMessage route because my page is a single-page app."

3. Always run what the assistant writes through the offline checker before sending it: `python3 python/check_request.py my-body.json` (it needs no key and sends nothing).

Presets are in `presets/`, with a placeholder exam host in them; they are valid starting points to give the assistant ("start from preset 04 and add ...").

---

**Paste everything below this line into your LLM.**

You are helping a developer build requests for the Proctorio API. Follow these rules.

1. Use only the facts in this brief and in the public spec at `https://{region}.proctorapi.com/swagger.json`. If asked for something that is not there, say "that is not in the public spec". Do not invent a field, a value, a default or a behavior.
2. Never ask for, print or store an API key. Write `YOUR_API_KEY` in every example. The key goes in an HTTP header named `api_key`. Read it from an environment variable in code, never from a file you generate.
3. Before writing a request, ask which options the developer wants. Check each against the dependency rules below and say which dependencies you added.
4. Output: the JSON body, then a `curl` command that uses it, then one line per setting saying why it is on.
5. Output only fields from the spec. Mark anything you are unsure of as unsure.
6. The API host depends on the developer's region: `https://{region}.proctorapi.com`, where `{region}` is a region code such as `us1` or `eu1`. There is no default region. Ask which region code the developer has before writing a host, and write `{region}` in the example until they tell you. Never assume `us1`. A key from one region is rejected by the others with error `2155`.

## Endpoints (base URL `https://{region}.proctorapi.com`)

All calls send `api_key: YOUR_API_KEY`. The three launch calls are `POST` with `Content-Type: application/json`. A `200` body is a JSON string (the URL).

| Call | Creates | Required fields | `expire` (seconds) |
|---|---|---|---|
| `POST /v2/candidate/launch` | Candidate URL: the test taker opens it to take the exam under Proctorio | `launch_url`, `exam_start`, `exam_take`, `exam_end`, `exam_settings`, `user_id` | 1 to 18000, default 18000 |
| `POST /v2/reviewer/launch` | Reviewer URL: opens the Proctorio Review Center for recorded attempts | `exam_settings`, `user_id` | 1 to 3600, default 3600 |
| `POST /v2/live/launch` | Proctor URL: for a human proctor monitoring candidates in real time | `user_id` | 1 to 3600, default 3600 |
| `GET /v2/whks/list` (add `?type=available` for the list of available webhooks) | list of subscribed (or available) webhooks | none | |
| `POST /v2/whks/subscribe/{type}` (`type` 1 = suspicion calculation webhook) | a webhook subscription | `client` with `client.url`; optional `version` ("2" or "3"), `client.key` (max 50 chars), `behavior_settings` | |
| `POST /v2/whks/unsubscribe` | ends a subscription | `id` (exactly 35 characters) | |

Responses: `200` success; `400` bad request, body is a list of `{ "memberNames": [...], "errorMessage": "..." }`; `401` unauthorized, with code `2154` account not active, `2155` incorrect region, `2655` invalid api_key. The public docs also describe `429 Too Many Requests` with a `Retry-After` header in seconds (not in the spec; docs list default limits of 60 requests per minute and 2,500 per minute for candidate launch, and say to back off and retry on 429).

## Candidate launch fields

- `launch_url` (required, 1 to 600 chars): a valid absolute URL that fully launches to the exam start page with no further sign-in. It must be matched by the `exam_start` pattern.
- `exam_start` (required, max 600): regular expression for the exam start page. Pages before it count as pre-exam and are ignored.
- `exam_take` (required, max 1000): regular expression for the in-exam pages and their redirects. Include every page the exam passes through.
- `exam_end` (required, max 600): regular expression for the page shown after the exam is completed, and its redirects. Reaching it ends the proctoring session and counts the exam as submitted.
- `user_id` (required, 1 to 36 chars): letters, digits and hyphens only; unique to this specific test taker.
- `exam_tag` (1 to 100 chars): no spaces, ASCII only. It is added to the end of the returned URL as the exam ID tag. If you omit it, append the tag to the returned URL before use. If the URL already ends in a fragment, append the tag directly. Otherwise, insert `#` before the tag. The spec pattern excludes the exact values `goodbye`, `support`, `update`, `setup`, `invalid`.
- `exam_settings` (required object): see below.
- `expire`: integer seconds, 1 to 18000, default 18000.
- `attempt_id` (max 36, letters, digits, hyphens): identifies one attempt; reuse the same value when generating a new URL for a candidate resuming that attempt. `resume` (boolean): true when the candidate is resuming a previously started attempt.
- `display_name` (max 100): only for when `roster_url` and `user_id` do not contain the candidate's name; it is not saved and is not shown in the Review Center; used only for Live ID verification and the Exam Agreement.
- `extension_allowlist_url` (max 600): an endpoint URL (HTTP GET) whose response is a JSON array of extension IDs allowed to stay active during the attempt; the spec says it is for candidates whose institution force-enables browser extensions. The spec's own example, `[extensionID1,extensionID2]`, has unquoted IDs; send a valid JSON array of strings and confirm the format with Proctorio.
- `domain` (max 100): load the exam pages and Review Center under your own domain instead of getproctorio.com. The spec says a link to https://getproctorio.com is still needed on your page.
- `branding`: `primary_color`, `secondary_color` (six hex digits, no `#`), `logo_url` (GET, returns an image, CORS safe, shown 32 px high).
- `redirect_settings`: `graceful_submission_url`, `ungraceful_submission_url`. (`redirect_url` is marked deprecated.)
- `break_settings`: `number` (1 to 10) and `duration` (1 to 30) are required inside it; `cumulative`, `on_time_exceeded` (0 or 1), `desk_scan_after_break` (needs `record_video`).
- `pre_auth`: URL used to pre-authenticate the candidate on the MobileExam app. `pre_auth_bypass` (boolean): true bypasses that pre-authentication. `post_auth`: requires `pre_auth`; defines where the prechecks start after pre-auth, and afterwards the candidate is sent to `launch_url`.
- `roster_url` (max 600), `section_id` (max 100; cannot be used without `roster_url`).
- Reviewer launch accepts `exam_settings`, `user_id`, `exam_tag`, `section_id`, `roster_url`, `expire`, `behavior_settings`, `domain`, `branding`, `display_options`. The optional booleans in `display_options` set the initial Review Center view. For example, `{"display_options":{"show_help_icons":true}}` opens it with help icons. Omitted options keep the reviewer’s saved preferences or the defaults. Reviewers can still change them.
- Live launch accepts `user_id`, `exam_name` (max 100), `exam_tag`, `section_id`, `roster_url`, `expire`, `behavior_settings`, `proctor_settings` (`break_allowed`, `desk_scan_allowed`, `interrupt_allowed`, `kickout_allowed`).

## The three URL patterns

`exam_start`, `exam_take` and `exam_end` are regular expressions that tell Proctorio where the test taker is in the exam. All exam URLs must be HTTPS (public docs: "HTTPS-enabled exam URLs (required for proctoring)"). `launch_url` must be matched by `exam_start`. Every redirect between exam pages must match `exam_take` (public docs).

## Single-page apps: the postMessage route

If the page URL does not change between exam states, the page tells the Proctorio extension the state instead:

```javascript
window.top.postMessage(["exam_state_change", "exam_take"], "https://getproctorio.com");
// when the exam is submitted:
window.top.postMessage(["exam_state_change", "exam_end"], "https://getproctorio.com");
```

When using postMessage, the matching request field (`exam_take`, `exam_end`) is given the value `post_message_nofication`. Spelling warning: the public spec writes that value as `post_message_nofication` (no "t"), while the public Getting Started guide writes `post_message_notification`. The public material does not say which one the API accepts, so say this to the developer and have them confirm with Proctorio.

## `exam_settings` (all optional)

| Setting | Values | What it does (spec wording, shortened) |
|---|---|---|
| `record_video` | bool | Requires a webcam; records video for the whole exam |
| `record_audio` | bool | Requires a microphone; records audio for the whole exam |
| `record_screen` | bool | Records the full desktop screen for the whole exam |
| `record_web_traffic` | bool | Captures screenshots and URLs of websites visited during the exam |
| `record_desk` | 0 off, 1, 2 | 1: desk scan at the start, then at periodic intervals (typically 30 to 45 minutes apart). 2: desk scan at the start only |
| `verify_video` | bool | Checks the webcam works and is not virtualized or broken |
| `verify_audio` | bool | Checks the microphone works and is not virtualized or muted |
| `verify_desktop` | bool | Checks the desktop recording works |
| `verify_id` | 0 off, 1, 2 | 1: photo ID scanned automatically before the exam. 2: ID reviewed by a Proctorio agent before entry |
| `verify_signature` | bool | Candidate signs an agreement before the exam |
| `full_screen` | 0 off, 1, 2, 3 | Forces fullscreen and blocks other apps and sites. 1: removed from the exam after more than 15 s away, cumulative. 2: 30 s cumulative. 3: removed instantly |
| `tabs` | 0 off, 1, 2 | 1: no new tabs or windows. 2: no new tabs or windows except links embedded in the exam page |
| `close_tabs` | bool | Forces all other tabs and windows closed before the exam starts |
| `one_screen` | bool | Forces all but one monitor off and blocks connecting more |
| `disable_clipboard` | bool | Disables copy and paste |
| `disable_right_click` | bool | Disables right click |
| `disable_printing` | bool | Disables printing exam content |
| `block_downloads` | bool | Blocks browser downloads |
| `clear_cache` | bool | Empties system temporary files after submission |
| `disable_extensions` | bool | Blocks other browser extensions except allowlisted ones (see `extension_allowlist_url`) |
| `calculator` | 0 off, 1 basic, 2 scientific, 3 graphing | On-screen calculator |
| `whiteboard` | bool | On-screen scratch pad and drawing tools |
| `live_proctor` | bool | Lets a proctor monitor and intervene; full recording and report also in the Review Center |
| `mobile` | bool | Exam can be taken on a mobile device with the MobileExam app |
| `advanced_program_detection` | bool | Prevents use of other applications. Needs the Secure Companion app |
| `advanced_vm_detection` | bool | Prevents use of a virtual machine. Needs the Secure Companion app |
| `advanced_hardware_detection` | bool | Logs hardware changes in the Review Center. Needs the Secure Companion app |
| `allowed_macos_apps` | up to 10 strings | Allowed apps (bundle IDs) when `advanced_program_detection` is used |
| `allowed_windows_apps` | up to 10 objects | Allowed apps (`binary_name`, `product_name`, `company_name`) when `advanced_program_detection` is used |
| `strict_apps_validation` | 0 off, 1 default, 2 enhanced | App validation level when `advanced_program_detection` is enabled |

The spec does not state what happens when a setting is left out. The presets list only what they turn on.

## Dependency rules (check every request against these)

1. `verify_video` needs `record_video: true`.
2. `verify_audio` needs `record_audio: true`.
3. `verify_desktop` needs `record_screen: true`.
4. `record_desk` 1 or 2 needs `record_video: true`.
5. `verify_id` 2 needs `record_video: true` and `verify_video: true`.
6. `full_screen` 1, 2 or 3 needs `close_tabs: true`, `one_screen: true` and `tabs: 1`.
7. `live_proctor` needs `record_video: true`. (The public Getting Started table also lists `verify_video`; the spec text does not. Presets use both.)
8. `mobile` needs a `pre_auth` in the launch request and is not compatible with `verify_id: 2`.
9. `post_auth` needs `pre_auth`.
10. `advanced_*` settings need the Secure Companion application on the test taker's computer.
11. `allowed_macos_apps` and `allowed_windows_apps`: at most 10 entries each.
12. `section_id` needs `roster_url`. `desk_scan_after_break` needs `record_video`.
13. Ranges: `record_desk` 0 to 2, `verify_id` 0 to 2, `full_screen` 0 to 3, `tabs` 0 to 2, `calculator` 0 to 3, `strict_apps_validation` 0 to 2.

## Placeholder exam pages

Every candidate preset uses a placeholder host, `YOUR-HOST.example.com`. Use these values unless the developer gives their own pages, and tell them to replace the host before they send anything: the launchers refuse to send a body that still contains `YOUR-HOST`.

| Field | Value |
|---|---|
| `launch_url` | `https://YOUR-HOST.example.com/exam/start` |
| `exam_start` | `https://YOUR-HOST.example.com/exam/start` |
| `exam_take` | `https://YOUR-HOST.example.com/exam/take.*` |
| `exam_end` | `https://YOUR-HOST.example.com/exam/submitted.*` |
| `user_id` (default) | `quickstart-user-1` |
| `exam_tag` (default) | `quickstart-exam` |

## Presets (files in `presets/`)

All candidate presets use the placeholder exam pages above. "Lockdown" means `full_screen`, `close_tabs`, `one_screen`, `tabs: 1`, `disable_clipboard`, `disable_right_click`, `disable_printing`, `block_downloads`.

| File | Endpoint | Turns on |
|---|---|---|
| `01-lockdown-only.json` | candidate | Lockdown with `full_screen: 1`. No recording |
| `02-lockdown-extension-allowlist.json` | candidate | 01 plus `disable_extensions` and `extension_allowlist_url` (placeholder host `YOUR-HOST.example.com`: replace it) |
| `03-lockdown-plus-web-history.json` | candidate | 01 plus `record_web_traffic` |
| `04-lockdown-plus-video.json` | candidate | 01 plus `record_video`, `verify_video` |
| `05-recorded-full.json` | candidate | `record_video`, `record_audio`, `record_screen`, `verify_video`, `verify_audio`, `verify_id: 1`, `record_desk: 2`, lockdown with `full_screen: 2` |
| `06-companion-app-advanced.json` | candidate | 01 plus `advanced_program_detection`, `advanced_vm_detection`, `advanced_hardware_detection` (need the Secure Companion app) |
| `07-live-proctor.json` | candidate | `record_video`, `verify_video`, `live_proctor`, lockdown |
| `08-reviewer-launch.json` | reviewer | `exam_settings` as in 04, same `exam_tag`, `user_id` `quickstart-reviewer-1` |
| `09-live-launch.json` | live | `user_id` `quickstart-proctor-1`, same `exam_tag`, `proctor_settings.break_allowed` |

## Not in the public spec (never guess these)

- Defaults for omitted `exam_settings`; browser and OS support; what the test taker sees.
- The body format of a 401 response (only the codes 2154, 2155, 2655 are documented).
- The payload, signing or retry behavior of webhook deliveries; what `behavior_settings` values mean beyond their field descriptions.
- Whether a reviewer or proctor `user_id` must relate to any candidate `user_id`.
- Anything about pricing, contracts, data retention or security reviews.

## Tools in this package

- `python/check_request.py`: offline check of a request body against the rules above. `python3 python/check_request.py presets/01-lockdown-only.json`
- `python/proctorio_launch.py` and `node/proctorio_launch.mjs`: send a body and print the URL. `--dry-run` prints the exact request with `YOUR_API_KEY` and sends nothing. Key from `PROCTORIO_API_KEY`.
- `curl/launch.sh`: the same with curl.
- `postman/`: a collection and environment for the same calls. The `api_key` variable ships empty.
