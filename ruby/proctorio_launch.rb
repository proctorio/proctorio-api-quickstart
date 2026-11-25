#!/usr/bin/env ruby
# frozen_string_literal: true

# proctorio_launch.rb - send a launch request body to the Proctorio API and print the URL.
#
# Usage (from the root of this repository):
#     export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
#     ruby ruby/proctorio_launch.rb presets/01-lockdown-only.json --region us1 --dry-run
#     ruby ruby/proctorio_launch.rb presets/01-lockdown-only.json --region us1 --user-id alice-001
#     ruby ruby/proctorio_launch.rb presets/08-reviewer-launch.json --region us1 --endpoint reviewer
#
# Instead of repeating --region you can set it once:
#     export PROCTORIO_REGION=us1             # the region code your Proctorio contact gave you
#
# Options:
#     --user-id ID        replace user_id in the body (letters, digits, hyphens)
#     --exam-tag TAG      replace exam_tag in the body
#     --expire N          set expire (seconds; candidate max 18000, reviewer/live max 3600)
#     --endpoint E        candidate (default), reviewer or live
#     --region CODE       your region code, such as us1 or eu1 (or the PROCTORIO_REGION environment
#                         variable); there is no default. The API host is https://CODE.proctorapi.com
#     --base-url URL      a full URL instead of a region, for a proxy or a test server
#                         (or the PROCTORIO_BASE_URL environment variable)
#     --dry-run           print the exact request (key shown as YOUR_API_KEY) and send nothing
#
# Where the request goes, first one set wins: --base-url, --region, PROCTORIO_BASE_URL,
# PROCTORIO_REGION. There is no default region: if none is given the tool refuses (a dry run
# too, because it prints the URL) rather than guess.
#
# Output: on success the URL is the only thing printed on stdout (status lines go to
# stderr), so URL=$(ruby ruby/proctorio_launch.rb ...) works.
# Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally
# (bad arguments, unreadable preset, no or bad region, missing or malformed key, plain http:// to
# a remote host).
#
# The key is read only from the PROCTORIO_API_KEY environment variable. It is never
# printed, never written to a file, and is scrubbed from anything the server sends back.
#
# This version does NOT check the body offline (required fields, dependency rules such as
# full_screen needing close_tabs). It sends the body as it is and shows the API's own
# answer. To check a body first, run:
#     python3 python/check_request.py presets/01-lockdown-only.json
#
# Standard library only. Runs on Ruby 2.6 and newer.

require "json"
require "net/http"
require "optparse"
require "time"
require "uri"

REGION_PATTERN = /\A[a-z]{2,3}[0-9]{1,2}\z/ # us1, eu1, au1, uk1, ...
PATHS = {
  "candidate" => "/v2/candidate/launch",
  "reviewer" => "/v2/reviewer/launch",
  "live" => "/v2/live/launch"
}.freeze
URL_NAMES = { "candidate" => "Candidate URL", "reviewer" => "Reviewer URL", "live" => "Proctor URL" }.freeze
MAX_RETRIES = 3          # 429 retries (4 requests at most)
MAX_WAIT_SECONDS = 120   # longest Retry-After this tool will sleep for
TIMEOUT_SECONDS = 30
USER_AGENT = "proctorio-quickstart/1.0 (ruby)"
LOOPBACK = %w[127.0.0.1 localhost ::1].freeze

# Public docs, Error Handling: "401 Error Codes".
CODES_401 = {
  "2154" => ["account not active",
             "Your Proctorio account is not active. Contact your Proctorio account manager."],
  "2155" => ["incorrect region",
             "This key belongs to a different region than the one in use. Use the region code " \
             "your Proctorio contact gave you (--region, or PROCTORIO_REGION)."],
  "2655" => ["invalid api_key",
             "The key was not accepted. Check the value of PROCTORIO_API_KEY: no quotes, no spaces, " \
             "no line break at the end."]
}.freeze

# Raised for anything this tool refuses to do locally. main turns it into exit code 2.
class Refusal < StandardError; end

# The API key, once it is known (plus its JSON-escaped spelling, in case a server echoes the
# request body back). Everything printed goes through out/err, which blank these out, so the
# key cannot reach the terminal even if the server repeats it or an exception message holds it.
SECRETS = []

def redact(text)
  SECRETS.inject(text.to_s.scrub) { |shown, secret| shown.gsub(secret, "[redacted]") }
end

def out(text = "")
  $stdout.puts(redact(text))
  $stdout.flush
end

def err(text = "")
  $stderr.puts(redact(text))
end

# --- command line -----------------------------------------------------------------------------

def parse_options(argv)
  # Command line strings are tagged with the locale's encoding. Declare them UTF-8 (what the
  # JSON body needs) and refuse bytes that are not, which would crash OptionParser itself.
  argv = argv.map { |arg| arg.dup.force_encoding(Encoding::UTF_8) }
  bad = argv.find { |arg| !arg.valid_encoding? }
  raise Refusal, "proctorio_launch.rb: an argument is not valid UTF-8: #{bad.scrub.inspect}" if bad

  options = { endpoint: "candidate", dry_run: false, help: false }
  parser = OptionParser.new do |o|
    o.banner = "Usage: ruby proctorio_launch.rb PRESET [options]"
    o.separator ""
    o.separator "Send a launch request body to the Proctorio API and print the returned URL."
    o.separator "PRESET is a JSON request body file, e.g. presets/01-lockdown-only.json."
    o.separator "The API key is read from the PROCTORIO_API_KEY environment variable."
    o.separator ""
    o.separator "Options:"
    o.on("--user-id ID", "replace user_id in the body") { |v| options[:user_id] = v }
    o.on("--exam-tag TAG", "replace exam_tag in the body") { |v| options[:exam_tag] = v }
    o.on("--expire N", "set expire (seconds)") { |v| options[:expire] = v }
    o.on("--endpoint E", "candidate (default), reviewer or live") { |v| options[:endpoint] = v }
    o.on("--region CODE", "your region code, such as us1 or eu1",
         "(or PROCTORIO_REGION); there is no default") { |v| options[:region] = v }
    o.on("--base-url URL", "a full URL instead of a region, for a proxy",
         "or a test server (or PROCTORIO_BASE_URL)") { |v| options[:base_url] = v }
    o.on("--dry-run", "print the exact request (key shown as YOUR_API_KEY)",
         "and send nothing") { options[:dry_run] = true }
    o.on("-h", "--help", "show this help") { options[:help] = true }
    o.separator ""
    o.separator "Where the request goes, first one set wins: --base-url, --region, PROCTORIO_BASE_URL,"
    o.separator "PROCTORIO_REGION. Without any of them the tool refuses (a dry run too)."
    o.separator "On success the URL is the only thing printed on stdout."
    o.separator "Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally."
  end

  # permute (not parse!) so flags may come before or after the preset, even if POSIXLY_CORRECT is set.
  begin
    rest = parser.permute(argv)
  rescue OptionParser::ParseError => e
    raise Refusal, "proctorio_launch.rb: #{e.message}\nRun with --help for usage."
  end

  if options[:help]
    options[:help_text] = parser.help
    return options
  end
  unless PATHS.key?(options[:endpoint])
    raise Refusal, "--endpoint must be one of: #{PATHS.keys.sort.join(', ')}"
  end
  raise Refusal, "A preset file is required, e.g. presets/01-lockdown-only.json\nRun with --help for usage." if rest.empty?
  raise Refusal, "Only one preset file is accepted (got #{rest.size})." if rest.size > 1

  options[:preset] = rest.first
  options
end

# --- request body -----------------------------------------------------------------------------

def load_body(path)
  # Read as bytes and declare them UTF-8 ourselves, so the result does not depend on the locale.
  text = File.binread(path).force_encoding(Encoding::UTF_8)
  raise Refusal, "Cannot use #{path}: the file is not valid UTF-8." unless text.valid_encoding?

  begin
    body = JSON.parse(text.delete_prefix("\uFEFF")) # tolerate a byte order mark from Windows editors
  rescue JSON::ParserError => e
    # Some json versions put the whole rest of the file in the message: squeeze it to one short line.
    detail = e.message.sub(/\A\d+: /, "").gsub(/\s+/, " ").strip
    detail = "#{detail[0, 80]}..." if detail.length > 80
    raise Refusal, "Cannot use #{path}: not valid JSON (#{detail})."
  end
  raise Refusal, "#{path} must contain a JSON object." unless body.is_a?(Hash)

  body
rescue SystemCallError => e
  # "No such file or directory @ rb_sysopen - path" -> keep only the part a person needs
  raise Refusal, "Cannot use #{path}: #{e.message.sub(/ @ .*\z/m, '')}."
end

# Replaces keys in place, so they keep their position in the body; new keys go at the end.
def apply_overrides(body, options)
  body["user_id"] = options[:user_id] if options[:user_id]
  body["exam_tag"] = options[:exam_tag] if options[:exam_tag]
  return unless options[:expire]

  unless options[:expire].match?(/\A[+-]?\d+\z/)
    raise Refusal, "--expire must be a whole number of seconds, got #{options[:expire].inspect}"
  end
  # Base 10 on purpose: a bare Integer("010") would read octal.
  body["expire"] = Integer(options[:expire], 10)
end

def encode_body(body)
  # Keys stay in their original order and non-ASCII text is kept as is. The old json bundled
  # with Ruby 2.6 spreads an empty list or object over several lines ("[\n\n  ]"); close them
  # up so every Ruby version (and every other launcher) prints [] and {}. Only structure can
  # contain a raw newline, never a string value, so this cannot touch the data.
  JSON.pretty_generate(body).gsub(/([\[{])\n\s*([\]}])/, '\1\2')
rescue JSON::GeneratorError => e
  raise Refusal, "The request body could not be encoded as JSON: #{e.message.lines.first.to_s.strip}"
end

# --- where to send it, and with which key ---------------------------------------------------------

# The base URL as given, or built from a region code. Order, first one set wins:
# --base-url, --region, PROCTORIO_BASE_URL, PROCTORIO_REGION. There is no default region.
def base_url_from(options)
  return options[:base_url] unless options[:base_url].to_s.empty?

  region = options[:region]
  source = "--region"
  if region.nil? # no --region flag at all, so the environment is consulted
    return ENV["PROCTORIO_BASE_URL"] unless ENV["PROCTORIO_BASE_URL"].to_s.empty?

    region = ENV["PROCTORIO_REGION"]
    source = "PROCTORIO_REGION"
  end

  region = region.to_s.scrub.strip
  if region.empty?
    raise Refusal, "No region given. Pass --region (for example us1 or eu1) or set PROCTORIO_REGION. " \
                   "Use the region code your Proctorio contact gave you; the regions are listed at " \
                   "https://proctorio.com/developers."
  end
  code = region.downcase # UK1 is fine
  unless code.match?(REGION_PATTERN)
    raise Refusal, "#{source} must be a region code such as us1 or eu1, not a host name or URL " \
                   "(got '#{region}'). Use --base-url for a full URL."
  end
  "https://#{code}.proctorapi.com"
end

# Returns the base URL text (without a trailing slash) and its parsed form.
def resolve_base_url(options)
  raw = base_url_from(options)
  text = raw.scrub.sub(%r{/+\z}, "")
  uri = begin
    URI.parse(text)
  rescue URI::InvalidURIError
    nil
  end
  unless uri.is_a?(URI::HTTP) && !uri.hostname.to_s.empty? # URI::HTTPS is a URI::HTTP too
    raise Refusal, "The base URL must look like https://host (got #{raw.inspect}). " \
                   "Set it with --base-url or PROCTORIO_BASE_URL."
  end
  [text, uri]
end

def read_key
  key = ENV.fetch("PROCTORIO_API_KEY", "").b.strip
  if key.empty?
    raise Refusal, ["PROCTORIO_API_KEY is not set.",
                    "Set it in your shell first (your Proctorio contact supplies the key separately):",
                    "  export PROCTORIO_API_KEY=...",
                    "Use --dry-run to look at the request without a key."].join("\n")
  end
  # Only printable ASCII is allowed: spaces, line breaks and other control characters would
  # corrupt the header, and non-ASCII usually means the key was copied from a document.
  if key.bytes.any? { |byte| byte <= 0x20 || byte >= 0x7f }
    raise Refusal, "PROCTORIO_API_KEY contains spaces, a line break or non-ASCII characters; " \
                   "check how it was copied."
  end
  key.force_encoding(Encoding::UTF_8)
end

# The api_key header must never travel in the clear to another machine.
def refuse_plain_http(uri)
  return unless uri.scheme == "http" && !LOOPBACK.include?(uri.hostname.downcase)

  raise Refusal, "Refusing to send the api_key over plain http:// to #{uri.hostname}. Use an https:// base URL."
end

def request_text(url, body_text, key_shown)
  "POST #{url}\napi_key: #{key_shown}\nContent-Type: application/json\n\n#{body_text}"
end

# --- sending ------------------------------------------------------------------------------------

# One POST. Net::HTTP never follows redirects (which is what we want: the api_key header
# would go along), and it does not raise for 4xx/5xx; it hands back the response either way.
def post_once(uri, body_text, key)
  http = Net::HTTP.new(uri.hostname, uri.port)
  http.use_ssl = (uri.scheme == "https") # certificates are verified by default
  http.open_timeout = TIMEOUT_SECONDS
  http.read_timeout = TIMEOUT_SECONDS
  http.write_timeout = TIMEOUT_SECONDS

  request = Net::HTTP::Post.new(uri.request_uri,
                                "api_key" => key,
                                "Content-Type" => "application/json",
                                "Accept" => "application/json",
                                "User-Agent" => USER_AGENT)
  request.body = body_text
  http.request(request)
end

# Seconds to wait before retrying a 429. Retry-After may be a number of seconds or an HTTP
# date; fall back to exponential backoff (1, 2, 4 s) when it is missing or unreadable.
def retry_wait(header, attempt)
  value = header.to_s.strip
  return [value.to_i, "Retry-After header"] if value.match?(/\A\d+\z/)

  unless value.empty?
    begin
      return [[(Time.httpdate(value) - Time.now).ceil, 0].max, "Retry-After header"]
    rescue ArgumentError
      nil # not a date either, so use the backoff below
    end
  end
  [2**attempt, "no usable Retry-After header, using backoff"]
end

def describe_network_error(error)
  return "no answer within #{TIMEOUT_SECONDS} s" if error.is_a?(Timeout::Error)

  error.message.lines.first.to_s.strip
end

# Sends the request, retrying on 429, and returns the process exit code.
def launch(url, body_text, key, endpoint)
  uri = URI.parse(url)
  attempt = 0
  response = nil
  loop do
    begin
      response = post_once(uri, body_text, key)
    rescue StandardError => e
      # Net::HTTP raises many unrelated classes here (SocketError, Errno::*, Timeout::Error,
      # OpenSSL::SSL::SSLError, ...); for this tool they all mean "could not get an answer".
      err("Could not reach #{url}: #{describe_network_error(e)}")
      return 1
    end
    break unless response.code.to_i == 429

    if attempt >= MAX_RETRIES
      err("429 Too Many Requests: still rate limited after #{MAX_RETRIES} retries. Wait a bit and try again.")
      return 1
    end
    wait, why = retry_wait(response["Retry-After"], attempt)
    if wait > MAX_WAIT_SECONDS
      err("429 Too Many Requests: Retry-After is #{wait} s, longer than the #{MAX_WAIT_SECONDS} s " \
          "this tool will wait. Try again later.")
      return 1
    end
    attempt += 1
    err("429 Too Many Requests. Waiting #{wait} s before retry #{attempt} of #{MAX_RETRIES} (#{why}).")
    sleep(wait)
  end

  # The body arrives as raw bytes: declare it UTF-8 and replace anything that is not.
  text = response.body.to_s.dup.force_encoding(Encoding::UTF_8).scrub
  status = response.code.to_i
  return report_success(text, endpoint) if status == 200

  report_failure(status, response, text)
  1
end

# --- reading the answer ---------------------------------------------------------------------------

def parse_json(text)
  JSON.parse(text)
rescue JSON::ParserError
  nil
end

# Shows a server body: key removed first, then trimmed, then cut at 1500 characters.
# An empty body shows as the placeholder (default: nothing).
def show_body(text, limit: 1500, placeholder: "")
  shown = redact(text).strip
  shown = "#{shown[0, limit]} ...[truncated]" if shown.length > limit
  shown.empty? ? placeholder : shown
end

# A 200 carries the URL as a JSON string. Returns the exit code.
def report_success(text, endpoint)
  name = URL_NAMES.fetch(endpoint)
  value = parse_json(text)
  if value.is_a?(String) && !value.empty?
    err("200 OK. #{name}:")
    out(value)
    return 0
  end
  if value.nil? && text.strip.match?(%r{\Ahttps?://\S+\z})
    err("200 OK. #{name} (the response was not JSON-quoted):")
    out(text.strip)
    return 0
  end
  err("200 OK, but the response was not the documented JSON string:")
  err(show_body(text, placeholder: "(empty response)"))
  1
end

def report_failure(status, response, text)
  if status == 400
    explain_400(text)
  elsif status == 401
    explain_401(text)
  elsif status.between?(300, 399)
    err("HTTP #{status}: the server redirected to #{response['Location'] || 'an unknown address'}. " \
        "Not following it (the api_key would go along).")
    err("Check --base-url.")
  elsif status >= 500
    err("HTTP #{status}: Proctorio server error. The public docs suggest retrying with exponential backoff.")
    body = show_body(text)
    err(body) unless body.empty?
  else
    err("HTTP #{status}: unexpected response.")
    body = show_body(text)
    err(body) unless body.empty?
  end
end

# A 400 body is a JSON list of { memberNames: [...], errorMessage: "..." }, one per problem.
def explain_400(text)
  items = parse_json(text)
  if items.is_a?(Array) && !items.empty? && items.all? { |item| item.is_a?(Hash) }
    count = items.size
    err("400 Bad Request: Proctorio rejected the request body (#{count} problem#{'s' unless count == 1}):")
    items.each_with_index do |item, index|
      names = item["memberNames"] || []
      names = [names] unless names.is_a?(Array)
      field = names.map(&:to_s).join(", ")
      field = "(no field named)" if field.empty?
      err("  #{index + 1}. #{field}: #{item['errorMessage']}")
    end
    return
  end
  err("400 Bad Request. The response was not the documented list of validation errors:")
  err(show_body(text, placeholder: "(empty response)"))
end

# The documented 401 codes show up somewhere in the body; find them and explain each one.
def explain_401(text)
  # Look in the redacted text, so digits that belong to an echoed key are never mistaken for a code.
  codes = redact(text).scan(/(?<!\d)(?:2154|2155|2655)(?!\d)/).uniq
  unless codes.empty?
    codes.each do |code|
      short, help = CODES_401.fetch(code)
      err("401 Unauthorized: error #{code}, #{short}.")
      err("  #{help}")
    end
    return
  end
  err("401 Unauthorized. The response did not include one of the documented codes:")
  CODES_401.each { |code, (short, _help)| err("  #{code}  #{short}") }
  err("  Most likely the key is wrong or missing: check PROCTORIO_API_KEY.")
  body = show_body(text)
  err("Response body: #{body}") unless body.empty?
end

# --- main ---------------------------------------------------------------------------------------------

def main(argv)
  options = parse_options(argv)
  if options[:help]
    out(options[:help_text])
    return 0
  end

  body = load_body(options[:preset])
  apply_overrides(body, options)
  base, base_uri = resolve_base_url(options)
  url = base + PATHS.fetch(options[:endpoint])
  body_text = encode_body(body)

  if options[:dry_run]
    err("DRY RUN: nothing was sent.")
    err
    out(request_text(url, body_text, "YOUR_API_KEY"))
    return 0
  end

  if body_text.match?(/YOUR-HOST/i)
    raise Refusal, "#{options[:preset]} still contains the placeholder host YOUR-HOST. Copy the preset and replace those URLs " \
                   "with your own exam pages (see README.md), or use --dry-run to look at the request as it is. Nothing was sent."
  end

  key = read_key
  refuse_plain_http(base_uri)
  SECRETS.concat([key, key.to_json[1..-2]].uniq) # from here on, nothing printed can contain the key
  launch(url, body_text, key, options[:endpoint])
rescue Refusal => e
  err(e.message)
  2
end

if $PROGRAM_NAME == __FILE__
  begin
    exit main(ARGV)
  rescue Interrupt
    err("Interrupted.")
    exit 130
  end
end
