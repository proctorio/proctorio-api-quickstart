// proctorio-launch sends one launch request body to the Proctorio API and prints the URL it returns.
//
// Usage:
//
//	export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
//	cd go
//	go run . ../presets/01-lockdown-only.json --region us1 --dry-run
//	go run . ../presets/01-lockdown-only.json --region us1 --user-id alice-001
//	go run . ../presets/08-reviewer-launch.json --region us1 --endpoint reviewer
//
// (or build once with "go build -o proctorio-launch ." and run the binary instead of "go run .")
//
// Options:
//
//	--region CODE       region code such as us1 or eu1 (or the PROCTORIO_REGION environment variable)
//	--user-id ID        replace user_id in the body (letters, digits, hyphens)
//	--exam-tag TAG      replace exam_tag in the body
//	--expire N          set expire (seconds; candidate max 18000, reviewer/live max 3600)
//	--endpoint E        candidate (default), reviewer or live
//	--base-url URL      a full base URL instead of a region, e.g. for a proxy (or the PROCTORIO_BASE_URL environment variable)
//	--dry-run           print the exact request (key shown as YOUR_API_KEY) and send nothing
//
// There is no default region. Use the region code your Proctorio contact gave you; the request goes
// to https://<code>.proctorapi.com. If more than one of these is set, the first in this list wins:
// --base-url, --region, PROCTORIO_BASE_URL, PROCTORIO_REGION. With none of them the tool refuses to
// run, a dry run included (the dry run prints the URL, so it needs the region too).
//
// This Go version does NOT run the offline body checks (required fields, dependency rules such as
// full_screen needing close_tabs): it sends the body as it is and shows the API's own answer.
// To check a body first, run the Python tool:  python3 python/check_request.py presets/01-lockdown-only.json
//
// Output: on success the URL is the only thing printed on stdout (status lines go to stderr),
// so URL=$(proctorio-launch ...) works.
// Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally
// (bad arguments, unreadable preset, no region, missing or bad key, plain http:// to a remote host).
//
// The key is read only from the PROCTORIO_API_KEY environment variable. It is never printed,
// never written to a file, and is scrubbed from anything the server sends back.
// Standard library only, Go 1.21+.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"math"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	regionDomain = "proctorapi.com" // a region code such as eu1 lives at https://eu1.proctorapi.com
	userAgent    = "proctorio-quickstart/1.0 (go)"
	timeout      = 30 * time.Second
	maxRetries   = 3       // 429 retries (4 requests at most)
	maxWait      = 120     // longest Retry-After this tool will sleep for, in seconds
	maxResponse  = 1 << 20 // read at most 1 MiB of any response
	excerptLimit = 1500    // characters of a response body shown in an error message
)

// Exit codes.
const (
	exitOK       = 0
	exitRejected = 1 // the API or the network said no
	exitRefused  = 2 // refused locally: nothing was sent
)

// endpoint describes one of the three launch endpoints.
type endpoint struct {
	path    string
	urlName string // what the returned URL is called in the status line
}

var endpoints = map[string]endpoint{
	"candidate": {"/v2/candidate/launch", "Candidate URL"},
	"reviewer":  {"/v2/reviewer/launch", "Reviewer URL"},
	"live":      {"/v2/live/launch", "Proctor URL"},
}

// code401 is one documented 401 error code (public docs, Error Handling: "401 Error Codes").
type code401 struct{ code, short, help string }

var codes401 = []code401{
	{"2154", "account not active",
		"Your Proctorio account is not active. Contact your Proctorio account manager."},
	{"2155", "incorrect region",
		"This key belongs to a different region than the one in use. Use the region code your " +
			"Proctorio contact gave you (--region, or PROCTORIO_REGION)."},
	{"2655", "invalid api_key",
		"The key was not accepted. Check the value of PROCTORIO_API_KEY: no quotes, no spaces, " +
			"no line break at the end."},
}

const usage = `proctorio-launch - send a launch request body to the Proctorio API and print the URL.

Usage:
  proctorio-launch PRESET [options]

  export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
  proctorio-launch presets/01-lockdown-only.json --region us1 --dry-run
  proctorio-launch presets/01-lockdown-only.json --region us1 --user-id alice-001
  proctorio-launch presets/08-reviewer-launch.json --region us1 --endpoint reviewer

PRESET is a JSON request body file. Options:
  --region CODE     region code such as us1 or eu1 (or the PROCTORIO_REGION environment variable)
  --user-id ID      replace user_id in the body (letters, digits, hyphens)
  --exam-tag TAG    replace exam_tag in the body
  --expire N        set expire (seconds; candidate max 18000, reviewer/live max 3600)
  --endpoint E      candidate (default), reviewer or live
  --base-url URL    a full base URL instead of a region, e.g. for a proxy (or the PROCTORIO_BASE_URL environment variable)
  --dry-run         print the exact request (key shown as YOUR_API_KEY) and send nothing
  --no-check        accepted for compatibility with the Python launcher; has no effect here
  -h, --help        this text

There is no default region: use the region code your Proctorio contact gave you. If more than one
of --base-url, --region, PROCTORIO_BASE_URL and PROCTORIO_REGION is set, the first in that order
wins. With none of them the tool refuses to run, a dry run included.

IMPORTANT: this Go version does NOT run the offline checks (required fields, dependency
rules such as full_screen needing close_tabs). It sends the body as it is and shows the
API's own answer. To check a body first, run:
  python3 python/check_request.py presets/01-lockdown-only.json

Output: on success the URL is the only thing printed on stdout (status lines go to stderr).
Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally.
The key is read only from PROCTORIO_API_KEY, never printed, and scrubbed from server text.`

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

// run does the whole job and returns the exit code.
func run(args []string, stdout, stderr io.Writer) int {
	c := &console{stdout: stdout, stderr: stderr}

	opts, err := parseArgs(args)
	if err != nil {
		c.errf("proctorio-launch: %v", err)
		c.err("Run with --help for usage.")
		return exitRefused
	}
	if opts.help {
		c.out(usage)
		return exitOK
	}
	if opts.preset == "" {
		c.err("proctorio-launch: a preset file is required, e.g. presets/01-lockdown-only.json")
		c.err("Run with --help for usage.")
		return exitRefused
	}
	ep, ok := endpoints[opts.endpoint]
	if !ok {
		c.err("--endpoint must be one of: candidate, reviewer, live")
		return exitRefused
	}

	body, err := readBody(opts.preset)
	if err != nil {
		c.errf("Cannot use %s: %v", opts.preset, err)
		return exitRefused
	}
	for _, m := range opts.overrides {
		body.set(m.key, m.value)
	}
	payload, err := body.pretty()
	if err != nil {
		c.errf("Cannot encode the request body: %v", err)
		return exitRefused
	}

	baseArg, err := resolveBase(opts)
	if err != nil {
		c.err(err.Error())
		return exitRefused
	}
	base := strings.TrimRight(baseArg, "/")
	parsed, err := url.Parse(base)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Hostname() == "" {
		c.errf("The base URL (--base-url or PROCTORIO_BASE_URL) must look like https://host (got %q).", baseArg)
		return exitRefused
	}
	target := base + ep.path

	if opts.dryRun {
		// No key is read on a dry run, so there is nothing to leak.
		c.err("DRY RUN: nothing was sent.")
		c.err("")
		c.out(fmt.Sprintf("POST %s\napi_key: YOUR_API_KEY\nContent-Type: application/json\n\n%s", target, payload))
		return exitOK
	}

	if strings.Contains(strings.ToUpper(payload), "YOUR-HOST") {
		c.errf("%s still contains the placeholder host YOUR-HOST. Copy the preset and replace those URLs with your own exam pages "+
			"(see README.md), or use --dry-run to look at the request as it is. Nothing was sent.", opts.preset)
		return exitRefused
	}

	key := strings.TrimSpace(os.Getenv("PROCTORIO_API_KEY"))
	if key == "" {
		c.err("PROCTORIO_API_KEY is not set.")
		c.err("Set it in your shell first (your Proctorio contact supplies the key separately):")
		c.err("  export PROCTORIO_API_KEY=...")
		c.err("Use --dry-run to look at the request without a key.")
		return exitRefused
	}
	c.hide(key) // from here on, the key is scrubbed from everything that is printed
	if !plainKey(key) {
		c.err("PROCTORIO_API_KEY contains spaces, a line break or non-ASCII characters; check how it was copied.")
		return exitRefused
	}
	// The key travels in a header, so it must never go over plain http to another machine.
	if parsed.Scheme == "http" && !isLoopback(parsed.Hostname()) {
		c.errf("Refusing to send the api_key over plain http:// to %s. Use an https:// base URL.", parsed.Hostname())
		return exitRefused
	}

	resp, ok := sendWithRetry(c, target, base, []byte(payload), key)
	if !ok {
		return exitRejected
	}
	return report(c, ep, resp)
}

// options are the parsed command line.
type options struct {
	preset    string
	endpoint  string
	baseURL   string // --base-url; empty when not given
	region    string // --region; empty when not given
	dryRun    bool
	help      bool
	overrides requestBody // keys to replace in the preset, in command-line order
}

// parseArgs reads the command line by hand rather than with the flag package, because the
// preset comes first and the flags after it (flag.Parse stops at the first non-flag argument).
// Both "--user-id alice" and "--user-id=alice" work.
func parseArgs(args []string) (options, error) {
	opts := options{endpoint: "candidate"}
	var positional []string

	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "--" { // everything after this is a file name
			positional = append(positional, args[i+1:]...)
			break
		}
		if !strings.HasPrefix(arg, "-") || arg == "-" {
			positional = append(positional, arg)
			continue
		}

		name, value, hasValue := arg, "", false
		if strings.HasPrefix(arg, "--") {
			name, value, hasValue = strings.Cut(arg, "=")
		}
		switch name {
		case "-h", "--help":
			opts.help = true
			continue
		case "--dry-run":
			opts.dryRun = true
			continue
		case "--no-check":
			continue
		case "--user-id", "--exam-tag", "--expire", "--endpoint", "--base-url", "--region":
			if !hasValue {
				i++
				if i >= len(args) {
					return opts, fmt.Errorf("%s needs a value", name)
				}
				value = args[i]
			}
		default:
			return opts, fmt.Errorf("unknown option %s", name)
		}

		switch name {
		case "--user-id":
			opts.overrides = append(opts.overrides, member{"user_id", jsonString(value)})
		case "--exam-tag":
			opts.overrides = append(opts.overrides, member{"exam_tag", jsonString(value)})
		case "--expire":
			n, err := strconv.ParseInt(value, 10, 64)
			if err != nil {
				return opts, fmt.Errorf("--expire must be a whole number of seconds, got %q", value)
			}
			// A JSON number, not a string.
			opts.overrides = append(opts.overrides, member{"expire", json.RawMessage(strconv.FormatInt(n, 10))})
		case "--endpoint":
			opts.endpoint = value
		case "--base-url":
			opts.baseURL = value
		case "--region":
			opts.region = value
		}
	}

	if len(positional) > 1 {
		return opts, errors.New("only one preset file is accepted")
	}
	if len(positional) == 1 {
		opts.preset = positional[0]
	}
	return opts, nil
}

// regionPattern is a region code: a short country-style code and a number, such as us1, eu1 or uk1.
var regionPattern = regexp.MustCompile(`^[a-z]{2,3}[0-9]{1,2}$`)

// resolveBase works out the API base URL. There is no default region, so the caller has to give
// one. The first of these that is set wins (an empty value counts as not set):
// --base-url, --region, PROCTORIO_BASE_URL, PROCTORIO_REGION.
func resolveBase(opts options) (string, error) {
	if opts.baseURL != "" {
		return opts.baseURL, nil
	}
	if opts.region != "" {
		return regionURL("--region", opts.region)
	}
	if env := os.Getenv("PROCTORIO_BASE_URL"); env != "" {
		return env, nil
	}
	if env := os.Getenv("PROCTORIO_REGION"); env != "" {
		return regionURL("PROCTORIO_REGION", env)
	}
	return "", errors.New("No region given. Pass --region (for example us1 or eu1) or set PROCTORIO_REGION. " +
		"Use the region code your Proctorio contact gave you; the regions are listed at https://proctorio.com/developers.")
}

// regionURL turns a region code into its base URL. Only a bare code is accepted, never a host name,
// so a typo cannot send the key to some other host; a full URL goes in --base-url instead.
// source names where the value came from, for the error message.
func regionURL(source, value string) (string, error) {
	value = strings.TrimSpace(value)
	code := strings.ToLower(value)
	if !regionPattern.MatchString(code) {
		return "", fmt.Errorf("%s must be a region code such as us1 or eu1, not a host name or URL (got '%s'). "+
			"Use --base-url for a full URL.", source, value)
	}
	return "https://" + code + "." + regionDomain, nil
}

// member is one key of the request body. The value stays as raw JSON, so the preset is sent
// exactly as written apart from the keys that are replaced.
type member struct {
	key   string
	value json.RawMessage
}

// requestBody is a JSON object that remembers the order of its keys. (A Go map would not:
// encoding/json sorts map keys, which would shuffle the preset.)
type requestBody []member

// set replaces the value of key, keeping its place, or adds it at the end.
func (b *requestBody) set(key string, value json.RawMessage) {
	for i := range *b {
		if (*b)[i].key == key {
			(*b)[i].value = value
			return
		}
	}
	*b = append(*b, member{key, value})
}

// MarshalJSON writes the members in their stored order.
func (b requestBody) MarshalJSON() ([]byte, error) {
	var buf bytes.Buffer
	buf.WriteByte('{')
	for i, m := range b {
		if i > 0 {
			buf.WriteByte(',')
		}
		buf.Write(jsonString(m.key))
		buf.WriteByte(':')
		buf.Write(m.value)
	}
	buf.WriteByte('}')
	return buf.Bytes(), nil
}

// pretty renders the body indented by 2 spaces. Unlike json.Marshal's default, < > and & are
// left as they are (the body is read by people), and non-ASCII text is not turned into \u escapes.
func (b requestBody) pretty() (string, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(b); err != nil {
		return "", err
	}
	return strings.TrimSuffix(buf.String(), "\n"), nil
}

// jsonString encodes s as a JSON string without HTML escaping.
func jsonString(s string) json.RawMessage {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(s) // encoding a string cannot fail
	return bytes.TrimSuffix(buf.Bytes(), []byte("\n"))
}

// readBody reads a preset file: a single JSON object. A repeated key keeps its last value, as
// in the Python and Node launchers.
func readBody(path string) (requestBody, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		var pe *fs.PathError
		if errors.As(err, &pe) {
			err = pe.Err // "no such file or directory" without repeating the path
		}
		return nil, fmt.Errorf("cannot read the file: %v", err)
	}
	if !utf8.Valid(data) {
		return nil, errors.New("the file is not valid UTF-8")
	}

	dec := json.NewDecoder(bytes.NewReader(data))
	tok, err := dec.Token()
	if err == io.EOF {
		return nil, errors.New("the file is empty; it must contain a JSON object")
	}
	if err != nil {
		return nil, notJSON(err)
	}
	if d, ok := tok.(json.Delim); !ok || d != '{' {
		return nil, errors.New("the file must contain a JSON object")
	}

	var body requestBody
	for dec.More() {
		keyTok, err := dec.Token()
		if err != nil {
			return nil, notJSON(err)
		}
		var value json.RawMessage
		if err := dec.Decode(&value); err != nil {
			return nil, notJSON(err)
		}
		body.set(keyTok.(string), value) // inside an object, a key token is always a string
	}
	if _, err := dec.Token(); err != nil { // the closing brace
		return nil, notJSON(err)
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, errors.New("the file is not valid JSON: unexpected data after the object")
	}
	return body, nil
}

// notJSON words a decoder error for a person; the decoder itself just says "EOF" when the file
// stops in the middle of the object.
func notJSON(err error) error {
	if err == io.EOF || err == io.ErrUnexpectedEOF {
		return errors.New("the file is not valid JSON: it ends before the object is closed")
	}
	return fmt.Errorf("the file is not valid JSON: %v", err)
}

// plainKey reports whether key is printable ASCII with no spaces, which is all a header value
// from a real key should contain.
func plainKey(key string) bool {
	for _, r := range key {
		if r <= ' ' || r >= 0x7f {
			return false
		}
	}
	return true
}

func isLoopback(host string) bool {
	switch strings.ToLower(host) {
	case "127.0.0.1", "localhost", "::1":
		return true
	}
	return false
}

// console writes to stdout and stderr and scrubs the API key from everything it prints.
type console struct {
	stdout, stderr io.Writer
	scrubber       *strings.Replacer // nil until the key is known
}

// hide makes every later message replace the key with [redacted]. A server that echoes the key
// inside a JSON body may have escaped it (a quote, or the slash that base64 keys contain), so
// those spellings are replaced too.
func (c *console) hide(key string) {
	quoted, _ := json.Marshal(key)
	c.scrubber = strings.NewReplacer(
		key, "[redacted]",
		string(quoted[1:len(quoted)-1]), "[redacted]",
		strings.ReplaceAll(key, "/", `\/`), "[redacted]",
	)
}

func (c *console) redact(s string) string {
	if c.scrubber == nil {
		return s
	}
	return c.scrubber.Replace(s)
}

func (c *console) out(s string)               { fmt.Fprintln(c.stdout, c.redact(s)) }
func (c *console) err(s string)               { fmt.Fprintln(c.stderr, c.redact(s)) }
func (c *console) errf(f string, args ...any) { c.err(fmt.Sprintf(f, args...)) }

// excerpt is a response body made safe and short enough to show: scrubbed first (so a
// truncation cannot cut the key in half and leave part of it visible), then trimmed.
func (c *console) excerpt(body string) string {
	text := strings.TrimSpace(c.redact(body))
	if r := []rune(text); len(r) > excerptLimit {
		text = string(r[:excerptLimit]) + " ...[truncated]"
	}
	return text
}

// response is what the API answered.
type response struct {
	status int
	header http.Header
	body   string
}

// sendWithRetry POSTs the payload. On 429 it waits and tries again, at most maxRetries times.
// The bool is false when it has already printed why it gave up.
func sendWithRetry(c *console, target, base string, payload []byte, key string) (*response, bool) {
	client := &http.Client{
		Timeout: timeout,
		// Never follow a redirect: the api_key header would go along to wherever it points.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	for attempt := 0; ; attempt++ {
		resp, err := post(client, target, payload, key)
		if err != nil {
			c.errf("Could not reach %s: %s", base, networkReason(err))
			return nil, false
		}
		if resp.status != http.StatusTooManyRequests {
			return resp, true
		}
		if attempt == maxRetries {
			c.errf("429 Too Many Requests: still rate limited after %d retries. Wait a bit and try again.", maxRetries)
			return nil, false
		}
		wait, why := retryWait(resp.header.Get("Retry-After"), attempt)
		if wait > maxWait {
			c.errf("429 Too Many Requests: Retry-After is %d s, longer than the %d s this tool will wait. Try again later.",
				wait, maxWait)
			return nil, false
		}
		c.errf("429 Too Many Requests. Waiting %d s before retry %d of %d (%s).", wait, attempt+1, maxRetries, why)
		time.Sleep(time.Duration(wait) * time.Second)
	}
}

// post sends the request once.
func post(client *http.Client, target string, payload []byte, key string) (*response, error) {
	req, err := http.NewRequest(http.MethodPost, target, bytes.NewReader(payload))
	if err != nil {
		return nil, err
	}
	req.Header.Set("api_key", key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", userAgent)

	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxResponse))
	if err != nil {
		return nil, err
	}
	return &response{
		status: resp.StatusCode,
		header: resp.Header,
		body:   strings.ToValidUTF8(string(raw), "\uFFFD"),
	}, nil
}

// networkReason turns a transport error into one short phrase. url.Error would repeat the whole
// request URL, which is noise at best.
func networkReason(err error) string {
	var netErr net.Error
	if errors.As(err, &netErr) && netErr.Timeout() {
		return fmt.Sprintf("no answer within %d seconds", int(timeout.Seconds()))
	}
	var urlErr *url.Error
	if errors.As(err, &urlErr) {
		err = urlErr.Err
	}
	return err.Error()
}

var digitsOnly = regexp.MustCompile(`^[0-9]+$`)

// retryWait is how many seconds to wait after a 429. Retry-After may be a number of seconds or an
// HTTP date; when it is missing or unreadable, back off exponentially (1, 2, 4 s).
func retryWait(header string, attempt int) (seconds int, why string) {
	header = strings.TrimSpace(header)
	if digitsOnly.MatchString(header) {
		n, err := strconv.Atoi(header)
		if err != nil {
			n = math.MaxInt32 // too big to parse, so certainly over the limit
		}
		return n, "Retry-After header"
	}
	if t, err := http.ParseTime(header); err == nil {
		return max(0, int(math.Ceil(time.Until(t).Seconds()))), "Retry-After header"
	}
	return 1 << attempt, "no usable Retry-After header, using backoff"
}

// report prints what the API answered and returns the exit code.
func report(c *console, ep endpoint, resp *response) int {
	switch {
	case resp.status == http.StatusOK:
		return reportOK(c, ep, resp.body)
	case resp.status == http.StatusBadRequest:
		reportBadRequest(c, resp.body)
	case resp.status == http.StatusUnauthorized:
		reportUnauthorized(c, resp.body)
	case resp.status >= 300 && resp.status < 400:
		location := resp.header.Get("Location")
		if location == "" {
			location = "an unknown address"
		}
		c.errf("HTTP %d: the server redirected to %s. Not following it (the api_key would go along).", resp.status, location)
		c.err("Check --base-url.")
	case resp.status >= 500:
		c.errf("HTTP %d: Proctorio server error. The public docs suggest retrying with exponential backoff.", resp.status)
		if text := c.excerpt(resp.body); text != "" {
			c.err(text)
		}
	default:
		c.errf("HTTP %d: unexpected response.", resp.status)
		if text := c.excerpt(resp.body); text != "" {
			c.err(text)
		}
	}
	return exitRejected
}

var plainURL = regexp.MustCompile(`^https?://\S+$`)

// reportOK handles a 200. The documented answer is a JSON string holding the URL; a bare URL
// that is not JSON-quoted is accepted too. Only the URL goes to stdout.
func reportOK(c *console, ep endpoint, text string) int {
	var launchURL string
	if err := json.Unmarshal([]byte(text), &launchURL); err == nil && launchURL != "" {
		c.errf("200 OK. %s:", ep.urlName)
		c.out(launchURL)
		return exitOK
	}
	if trimmed := strings.TrimSpace(text); plainURL.MatchString(trimmed) {
		c.errf("200 OK. %s (the response was not JSON-quoted):", ep.urlName)
		c.out(trimmed)
		return exitOK
	}
	c.err("200 OK, but the response was not the documented JSON string:")
	c.err(orEmpty(c.excerpt(text)))
	return exitRejected
}

// reportBadRequest handles a 400. The documented answer is a list of
// {"memberNames": [...], "errorMessage": "..."}, one item per problem in the request body.
func reportBadRequest(c *console, text string) {
	var items []map[string]any
	if err := json.Unmarshal([]byte(text), &items); err == nil && len(items) > 0 && !hasNull(items) {
		plural := "s"
		if len(items) == 1 {
			plural = ""
		}
		c.errf("400 Bad Request: Proctorio rejected the request body (%d problem%s):", len(items), plural)
		for i, item := range items {
			names, _ := item["memberNames"].([]any)
			if names == nil && item["memberNames"] != nil {
				names = []any{item["memberNames"]} // a single name, not in a list
			}
			var fields []string
			for _, n := range names {
				fields = append(fields, anyText(n))
			}
			field := strings.Join(fields, ", ")
			if field == "" {
				field = "(no field named)"
			}
			c.errf("  %d. %s: %s", i+1, field, anyText(item["errorMessage"]))
		}
		return
	}
	c.err("400 Bad Request. The response was not the documented list of validation errors:")
	c.err(orEmpty(c.excerpt(text)))
}

// hasNull reports whether the decoded list holds a JSON null instead of an object.
func hasNull(items []map[string]any) bool {
	for _, item := range items {
		if item == nil {
			return true
		}
	}
	return false
}

// anyText shows a decoded JSON value as text.
func anyText(v any) string {
	switch t := v.(type) {
	case nil:
		return ""
	case string:
		return t
	}
	return fmt.Sprint(v)
}

var numbers = regexp.MustCompile(`[0-9]+`)

// reportUnauthorized handles a 401 by looking for the documented error codes in the body, which
// may be JSON or plain text. Go's regexp has no lookarounds, so the codes are found by taking
// whole runs of digits and keeping the ones that are exactly a code.
func reportUnauthorized(c *console, text string) {
	var found []code401
	for _, digits := range numbers.FindAllString(text, -1) {
		for _, known := range codes401 {
			if digits == known.code && !slices.Contains(found, known) {
				found = append(found, known)
			}
		}
	}
	if len(found) > 0 {
		for _, known := range found {
			c.errf("401 Unauthorized: error %s, %s.", known.code, known.short)
			c.err("  " + known.help)
		}
		return
	}
	c.err("401 Unauthorized. The response did not include one of the documented codes:")
	for _, known := range codes401 {
		c.errf("  %s  %s", known.code, known.short)
	}
	c.err("  Most likely the key is wrong or missing: check PROCTORIO_API_KEY.")
	if body := c.excerpt(text); body != "" {
		c.err("Response body: " + body)
	}
}

func orEmpty(s string) string {
	if s == "" {
		return "(empty response)"
	}
	return s
}
