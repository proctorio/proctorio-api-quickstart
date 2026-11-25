// ProctorioLaunch: send a launch request body to the Proctorio API and print the URL.
//
// Usage (run from the repository root, so preset paths such as presets/01-lockdown-only.json work):
//     export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
//     export PROCTORIO_REGION=us1             # the region code your Proctorio contact gave you
//     dotnet build csharp -c Release -o csharp/bin/launch
//     dotnet csharp/bin/launch/ProctorioLaunch.dll presets/01-lockdown-only.json --region us1 --dry-run
//     dotnet csharp/bin/launch/ProctorioLaunch.dll presets/01-lockdown-only.json --region us1 --user-id alice-001
//     dotnet csharp/bin/launch/ProctorioLaunch.dll presets/08-reviewer-launch.json --region us1 --endpoint reviewer
//   (while experimenting, "dotnet run --project csharp -- PRESET [options]" works too)
//
// Options:
//     --user-id ID        replace user_id in the body (letters, digits, hyphens)
//     --exam-tag TAG      replace exam_tag in the body
//     --expire N          set expire (seconds; candidate max 18000, reviewer/live max 3600)
//     --endpoint E        candidate (default), reviewer or live
//     --region CODE       your region code, such as us1 or eu1 (or the PROCTORIO_REGION environment variable);
//                         there is no default, the API host is https://CODE.proctorapi.com
//     --base-url URL      a full URL instead of a region, for a proxy or a test server
//                         (or the PROCTORIO_BASE_URL environment variable); wins over --region
//     --dry-run           print the exact request (key shown as YOUR_API_KEY) and send nothing
//
// Output: on success the URL is the only thing printed on stdout (status lines go to stderr),
// so URL=$(dotnet csharp/bin/launch/ProctorioLaunch.dll ...) works.
// Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally
// (bad arguments, unreadable preset, no region, missing or malformed key, plain http:// to a non-loopback host).
//
// The key is read only from the PROCTORIO_API_KEY environment variable. It is never printed, never
// written to a file, and is scrubbed from anything the server sends back.
//
// IMPORTANT: this version does NOT run the offline checks (required fields, dependency rules such as
// full_screen needing close_tabs). It sends the body as it is and shows the API's own answer. To check
// a body first, run:   python3 python/check_request.py presets/01-lockdown-only.json
//
// The API call in brief (public docs: https://proctorio.com/developers; the spec is the swagger.json
// file on your regional API host):
//   POST {base}/v2/candidate/launch   (or /v2/reviewer/launch, /v2/live/launch)
//   Headers: api_key: <your key>, Content-Type: application/json
//   Body:    the JSON request body (a "preset" file)
//   200  the body is a JSON string: the URL to open.
//   400  a JSON list of { "memberNames": [...], "errorMessage": "..." }, one entry per problem.
//   401  error code 2154 (account not active), 2155 (incorrect region) or 2655 (invalid api_key).
//   429  too many requests: wait for the Retry-After header, then try again.
//
// Standard library only (.NET 8 or newer).

using System.Globalization;
using System.Net.Http.Headers;
using System.Numerics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

return await Launcher.RunAsync(args);

/// <summary>Everything the program does. Top-level code above only forwards the exit code.</summary>
internal static class Launcher
{
    private const string ApiDomain = "proctorapi.com";    // a region code CODE becomes https://CODE.proctorapi.com
    private const string UserAgent = "proctorio-quickstart/1.0 (csharp)";
    private const int MaxRetries = 3;          // 429 retries (4 requests at most)
    private const int MaxWaitSeconds = 120;    // longest Retry-After this tool will sleep for
    private const int TimeoutSeconds = 30;
    private const int MaxShownBodyChars = 1500;

    private static readonly Dictionary<string, string> Paths = new()
    {
        ["candidate"] = "/v2/candidate/launch",
        ["reviewer"] = "/v2/reviewer/launch",
        ["live"] = "/v2/live/launch",
    };

    // What the 200 response is called in the status line.
    private static readonly Dictionary<string, string> UrlNames = new()
    {
        ["candidate"] = "Candidate URL",
        ["reviewer"] = "Reviewer URL",
        ["live"] = "Proctor URL",
    };

    // Plain http:// is only allowed for a server on this very machine (the local test mock).
    private static readonly string[] LoopbackHosts = { "127.0.0.1", "localhost", "::1", "[::1]" };

    // Public docs, Error Handling: "401 Error Codes".
    private static readonly (string Code, string Short, string Help)[] Codes401 =
    {
        ("2154", "account not active",
            "Your Proctorio account is not active. Contact your Proctorio account manager."),
        ("2155", "incorrect region",
            "This key belongs to a different region than the one in use. Use the region code your " +
            "Proctorio contact gave you (--region, or PROCTORIO_REGION)."),
        ("2655", "invalid api_key",
            "The key was not accepted. Check the value of PROCTORIO_API_KEY: no quotes, no spaces, " +
            "no line break at the end."),
    };

    private static readonly Regex Code401Pattern = new(@"(?<!\d)(2154|2155|2655)(?!\d)");
    private static readonly Regex PlainUrlPattern = new(@"\Ahttps?://\S+\z");

    // A region code: two or three letters, then one or two digits (us1, eu1, uk1, au1 ...). Letters of
    // either case are accepted here and lower-cased afterwards, so the lower-case form always matches
    // ^[a-z]{2,3}[0-9]{1,2}$. Plain ASCII ranges on purpose: nothing exotic can end up in the host name.
    private static readonly Regex RegionPattern = new(@"\A[A-Za-z]{2,3}[0-9]{1,2}\z");

    // The URL must be the only thing on stdout, and stderr carries everything else. Both are written
    // as UTF-8 with "\n" line endings on every platform.
    private static readonly TextWriter StdOut = MakeWriter(Console.OpenStandardOutput());
    private static readonly TextWriter StdErr = MakeWriter(Console.OpenStandardError());

    private static TextWriter MakeWriter(Stream stream) =>
        new StreamWriter(stream, new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\n" };

    private static void Out(string text = "") => StdOut.WriteLine(text);

    private static void Err(string text = "") => StdErr.WriteLine(text);

    private static readonly string HelpText = """
        ProctorioLaunch - send a launch request body to the Proctorio API and print the URL.

        Usage:
          export PROCTORIO_API_KEY=...            # credentials are supplied to you separately
          export PROCTORIO_REGION=us1             # the region code your Proctorio contact gave you
          dotnet ProctorioLaunch.dll PRESET [options]

        Examples:
          dotnet ProctorioLaunch.dll presets/01-lockdown-only.json --region us1 --dry-run
          dotnet ProctorioLaunch.dll presets/01-lockdown-only.json --region us1 --user-id alice-001
          dotnet ProctorioLaunch.dll presets/08-reviewer-launch.json --region us1 --endpoint reviewer

        PRESET is a JSON request body file.

        Options:
          --user-id ID      replace user_id in the body (letters, digits, hyphens)
          --exam-tag TAG    replace exam_tag in the body
          --expire N        set expire (seconds; candidate max 18000, reviewer/live max 3600)
          --endpoint E      candidate (default), reviewer or live
          --region CODE     your region code, such as us1 or eu1 (or the PROCTORIO_REGION environment
                            variable); there is no default, the API host is https://CODE.proctorapi.com
          --base-url URL    a full URL instead of a region, for a proxy or a test server
                            (or the PROCTORIO_BASE_URL environment variable); wins over --region
          --dry-run         print the exact request (key shown as YOUR_API_KEY) and send nothing
          -h, --help        this text

        IMPORTANT: this C# version does NOT run the offline checks (required fields, dependency
        rules such as full_screen needing close_tabs). It sends the body as it is and shows the
        API's own answer. To check a body first, run:
          python3 python/check_request.py presets/01-lockdown-only.json

        Output: on success the URL is the only thing printed on stdout (status lines go to stderr).
        Exit codes: 0 success or dry run, 1 the API (or the network) said no, 2 refused locally.
        The key is read only from PROCTORIO_API_KEY, never printed, and scrubbed from server text.
        """;

    // ------------------------------------------------------------------------------------------
    // Entry point
    // ------------------------------------------------------------------------------------------

    public static async Task<int> RunAsync(string[] args)
    {
        var redact = new Redactor();
        try
        {
            return await RunCoreAsync(args, redact);
        }
        catch (Refusal refusal)
        {
            Err(redact.Apply(refusal.Message));
            return 2;
        }
        catch (Exception ex)
        {
            // Last resort, so a surprise never ends as a stack trace (which could show request details).
            Err("Unexpected error: " + redact.Apply(Describe(ex)));
            return 1;
        }
    }

    private static async Task<int> RunCoreAsync(string[] args, Redactor redact)
    {
        Options opts = ParseArgs(args);
        if (opts.Help)
        {
            Out(HelpText);
            return 0;
        }
        if (opts.Preset is null)
        {
            throw Usage("a preset file is required, e.g. presets/01-lockdown-only.json");
        }

        // Load the preset and apply the command-line replacements. A key that is already in the
        // preset keeps its position; a new key is added at the end.
        JsonObject body = LoadPreset(opts.Preset);
        if (opts.UserId is not null) body["user_id"] = opts.UserId;
        if (opts.ExamTag is not null) body["exam_tag"] = opts.ExamTag;
        if (opts.Expire is not null) body["expire"] = opts.Expire.Value;   // a JSON number, not a string
        string bodyText = ToPrettyJson(body);

        // Where the request goes (a dry run prints this URL too, so it needs the region as well).
        string baseUrl = ResolveBaseUrl(opts);
        string url = baseUrl + Paths[opts.Endpoint];

        if (opts.DryRun)
        {
            // Show the request exactly as it would go out, with a placeholder where the key goes.
            Err("DRY RUN: nothing was sent.");
            Err();
            Out($"POST {url}\napi_key: YOUR_API_KEY\nContent-Type: application/json\n\n{bodyText}");
            return 0;
        }

        if (bodyText.Contains("YOUR-HOST", StringComparison.OrdinalIgnoreCase))
        {
            throw new Refusal(
                $"{opts.Preset} still contains the placeholder host YOUR-HOST. Copy the preset and replace those URLs with your own exam pages " +
                "(see README.md), or use --dry-run to look at the request as it is. Nothing was sent.");
        }

        // The key comes from the environment only: never from an argument, which would end up in
        // shell history and in the process list.
        string key = (Environment.GetEnvironmentVariable("PROCTORIO_API_KEY") ?? "").Trim();
        if (key.Length == 0)
        {
            throw new Refusal(
                "PROCTORIO_API_KEY is not set.\n" +
                "Set it in your shell first (your Proctorio contact supplies the key separately):\n" +
                "  export PROCTORIO_API_KEY=...\n" +
                "Use --dry-run to look at the request without a key.");
        }
        // A header value cannot hold spaces, control characters or non-ASCII text. Refuse here with a
        // clear message instead of failing inside the HTTP stack. (The message never shows the key.)
        if (key.Any(c => c <= ' ' || c >= '\u007f'))
        {
            throw new Refusal(
                "PROCTORIO_API_KEY contains spaces, a line break or non-ASCII characters; check how it was copied.");
        }
        redact.Add(key);   // from here on, every text we show goes through the scrubber

        var requestUri = new Uri(url);
        if (requestUri.Scheme == Uri.UriSchemeHttp && !LoopbackHosts.Contains(requestUri.Host, StringComparer.OrdinalIgnoreCase))
        {
            throw new Refusal(
                $"Refusing to send the api_key over plain http:// to {requestUri.Host}. Use an https:// base URL.");
        }

        return await CallApiAsync(requestUri, baseUrl, bodyText, key, opts.Endpoint, redact);
    }

    // ------------------------------------------------------------------------------------------
    // The HTTP call, with the 429 retry loop
    // ------------------------------------------------------------------------------------------

    private static async Task<int> CallApiAsync(
        Uri requestUri, string baseUrl, string bodyText, string key, string endpoint, Redactor redact)
    {
        // AllowAutoRedirect = false is a security setting: a redirect would carry the api_key header
        // to whatever address the response names. A 3xx is reported instead (see Report).
        using var handler = new HttpClientHandler { AllowAutoRedirect = false };
        using var client = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(TimeoutSeconds) };

        int retriesUsed = 0;
        Reply reply;
        while (true)
        {
            try
            {
                reply = await SendOnceAsync(client, requestUri, bodyText, key);
            }
            catch (TaskCanceledException)
            {
                // HttpClient reports its own timeout this way.
                Err($"Could not reach {redact.Apply(baseUrl)}: no answer within {TimeoutSeconds} seconds.");
                return 1;
            }
            catch (HttpRequestException ex)
            {
                Err($"Could not reach {redact.Apply(baseUrl)}: {redact.Apply(Describe(ex))}");
                return 1;
            }

            if (reply.Status != 429) break;

            if (retriesUsed >= MaxRetries)
            {
                Err($"429 Too Many Requests: still rate limited after {MaxRetries} retries. Wait a bit and try again.");
                return 1;
            }
            (BigInteger wait, string why) = ParseRetryAfter(reply.RetryAfter, retriesUsed);
            if (wait > MaxWaitSeconds)
            {
                Err($"429 Too Many Requests: Retry-After is {wait} s, longer than the {MaxWaitSeconds} s this tool will wait. Try again later.");
                return 1;
            }
            retriesUsed++;
            Err($"429 Too Many Requests. Waiting {wait} s before retry {retriesUsed} of {MaxRetries} ({why}).");
            await Task.Delay(TimeSpan.FromSeconds((int)wait));     // safe: wait is at most MaxWaitSeconds here
        }

        return Report(reply, endpoint, redact);
    }

    /// <summary>POST once. The response is read completely before the HTTP message is released.</summary>
    private static async Task<Reply> SendOnceAsync(HttpClient client, Uri requestUri, string bodyText, string key)
    {
        // A new request object per attempt: .NET does not allow sending the same one twice.
        using var request = new HttpRequestMessage(HttpMethod.Post, requestUri);
        request.Headers.TryAddWithoutValidation("api_key", key);
        request.Headers.Accept.ParseAdd("application/json");
        request.Headers.UserAgent.ParseAdd(UserAgent);
        // ByteArrayContent plus an explicit media type sends exactly "Content-Type: application/json"
        // (StringContent would add "; charset=utf-8").
        request.Content = new ByteArrayContent(Encoding.UTF8.GetBytes(bodyText));
        request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");

        using HttpResponseMessage response = await client.SendAsync(request);
        byte[] raw = await response.Content.ReadAsByteArrayAsync();
        return new Reply(
            (int)response.StatusCode,
            Encoding.UTF8.GetString(raw),          // bytes that are not valid UTF-8 become U+FFFD
            HeaderValue(response, "Retry-After"),
            HeaderValue(response, "Location"));
    }

    private static string? HeaderValue(HttpResponseMessage response, string name) =>
        response.Headers.TryGetValues(name, out IEnumerable<string>? values) ? string.Join(",", values) : null;

    /// <summary>
    /// How long to wait after a 429. Retry-After is either a number of seconds or an HTTP date; when it
    /// is missing or unreadable, fall back to exponential backoff (1, 2, 4 s).
    /// </summary>
    private static (BigInteger Seconds, string Why) ParseRetryAfter(string? header, int retriesUsed)
    {
        const string FromHeader = "Retry-After header";
        if (!string.IsNullOrWhiteSpace(header))
        {
            string value = header.Trim();
            if (value.All(char.IsAsciiDigit))
            {
                // BigInteger, so that an absurdly long number is shown as it is in the "too long" message.
                return (BigInteger.Parse(value, CultureInfo.InvariantCulture), FromHeader);
            }
            // The three HTTP date formats: RFC 1123, RFC 850 and asctime.
            string[] httpDateFormats = { "r", "dddd, dd-MMM-yy HH:mm:ss 'GMT'", "ddd MMM d HH:mm:ss yyyy" };
            if (DateTimeOffset.TryParseExact(value, httpDateFormats, CultureInfo.InvariantCulture,
                    DateTimeStyles.AssumeUniversal | DateTimeStyles.AllowWhiteSpaces, out DateTimeOffset retryAt))
            {
                long seconds = (long)Math.Ceiling((retryAt - DateTimeOffset.UtcNow).TotalSeconds);
                return (Math.Max(0, seconds), FromHeader);
            }
        }
        return (1L << retriesUsed, "no usable Retry-After header, using backoff");
    }

    // ------------------------------------------------------------------------------------------
    // Turning the response into output and an exit code
    // ------------------------------------------------------------------------------------------

    private static int Report(Reply reply, string endpoint, Redactor redact)
    {
        int status = reply.Status;
        string text = reply.Body;

        if (status == 200)
        {
            // Documented: the body is a JSON string holding the URL. An unquoted URL is accepted too.
            string? url = ReadJsonString(text);
            string label = UrlNames[endpoint];
            if (!string.IsNullOrEmpty(url))
            {
                Err($"200 OK. {label}:");
                Out(redact.Apply(url));     // the only line on stdout
                return 0;
            }
            if (PlainUrlPattern.IsMatch(text.Trim()))
            {
                Err($"200 OK. {label} (the response was not JSON-quoted):");
                Out(redact.Apply(text.Trim()));
                return 0;
            }
            Err("200 OK, but the response was not the documented JSON string:");
            Err(ShowBody(text, redact) is { Length: > 0 } shown ? shown : "(empty response)");
            return 1;
        }

        if (status == 400)
        {
            Handle400(text, redact);
        }
        else if (status == 401)
        {
            Handle401(text, redact);
        }
        else if (status >= 300 && status < 400)
        {
            // HttpClient was told not to follow it (see CallApiAsync).
            Err($"HTTP {status}: the server redirected to {redact.Apply(reply.Location ?? "an unknown address")}. " +
                "Not following it (the api_key would go along).");
            Err("Check --base-url.");
        }
        else if (status >= 500)
        {
            Err($"HTTP {status}: Proctorio server error. The public docs suggest retrying with exponential backoff.");
            ErrIfAny(ShowBody(text, redact));
        }
        else
        {
            Err($"HTTP {status}: unexpected response.");
            ErrIfAny(ShowBody(text, redact));
        }
        return 1;
    }

    private static void ErrIfAny(string text)
    {
        if (text.Length > 0) Err(text);
    }

    /// <summary>400: the documented body is a list of { memberNames, errorMessage }, one per problem.</summary>
    private static void Handle400(string text, Redactor redact)
    {
        List<(string Fields, string Message)>? problems = ReadValidationErrors(text);
        if (problems is null)
        {
            Err("400 Bad Request. The response was not the documented list of validation errors:");
            Err(ShowBody(text, redact) is { Length: > 0 } shown ? shown : "(empty response)");
            return;
        }

        int n = problems.Count;
        Err($"400 Bad Request: Proctorio rejected the request body ({n} problem{(n == 1 ? "" : "s")}):");
        for (int i = 0; i < n; i++)
        {
            string fields = problems[i].Fields.Length > 0 ? problems[i].Fields : "(no field named)";
            Err($"  {i + 1}. {redact.Apply(fields)}: {redact.Apply(problems[i].Message)}");
        }
    }

    /// <summary>Returns null when the text is not a non-empty JSON list of objects.</summary>
    private static List<(string Fields, string Message)>? ReadValidationErrors(string text)
    {
        try
        {
            using JsonDocument doc = JsonDocument.Parse(text);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Array || root.GetArrayLength() == 0
                || root.EnumerateArray().Any(item => item.ValueKind != JsonValueKind.Object))
            {
                return null;
            }

            var problems = new List<(string, string)>();
            foreach (JsonElement item in root.EnumerateArray())
            {
                var names = new List<string>();
                if (item.TryGetProperty("memberNames", out JsonElement member))
                {
                    if (member.ValueKind == JsonValueKind.Array)
                    {
                        names.AddRange(member.EnumerateArray().Select(AsText));
                    }
                    else
                    {
                        names.Add(AsText(member));
                    }
                }
                string message = item.TryGetProperty("errorMessage", out JsonElement m) ? AsText(m) : "";
                problems.Add((string.Join(", ", names.Where(name => name.Length > 0)), message));
            }
            return problems;
        }
        catch (JsonException)
        {
            return null;
        }
    }

    /// <summary>401: say which documented error code the body carries, with a hint what to do.</summary>
    private static void Handle401(string text, Redactor redact)
    {
        // Codes in the order they appear, each once.
        List<string> found = Code401Pattern.Matches(text).Select(m => m.Value).Distinct().ToList();
        if (found.Count > 0)
        {
            foreach (string code in found)
            {
                var (_, shortText, help) = Codes401.First(c => c.Code == code);
                Err($"401 Unauthorized: error {code}, {shortText}.");
                Err("  " + help);
            }
            return;
        }

        Err("401 Unauthorized. The response did not include one of the documented codes:");
        foreach (var (code, shortText, _) in Codes401)
        {
            Err($"  {code}  {shortText}");
        }
        Err("  Most likely the key is wrong or missing: check PROCTORIO_API_KEY.");
        string body = ShowBody(text, redact);
        if (body.Length > 0) Err("Response body: " + body);
    }

    /// <summary>The text of a JSON string, or null if the text is not a JSON string.</summary>
    private static string? ReadJsonString(string text)
    {
        try
        {
            using JsonDocument doc = JsonDocument.Parse(text);
            return doc.RootElement.ValueKind == JsonValueKind.String ? doc.RootElement.GetString() : null;
        }
        catch (Exception ex) when (ex is JsonException or InvalidOperationException)
        {
            return null;
        }
    }

    /// <summary>A JSON value as plain text: strings as they are, anything else as its JSON spelling.</summary>
    private static string AsText(JsonElement value) => value.ValueKind switch
    {
        JsonValueKind.String => value.GetString() ?? "",
        JsonValueKind.Null or JsonValueKind.Undefined => "",
        _ => value.GetRawText(),
    };

    /// <summary>A server's text made safe to print: key removed first, then trimmed and shortened.</summary>
    private static string ShowBody(string text, Redactor redact)
    {
        // Scrub before cutting, so a key that straddles the cut cannot survive as half a key.
        string shown = redact.Apply(text).Trim();
        if (shown.Length <= MaxShownBodyChars) return shown;
        int cut = MaxShownBodyChars;
        if (char.IsHighSurrogate(shown[cut - 1])) cut--;     // do not split an emoji in half
        return shown[..cut] + " ...[truncated]";
    }

    // ------------------------------------------------------------------------------------------
    // Arguments and the preset file
    // ------------------------------------------------------------------------------------------

    private static Options ParseArgs(string[] args)
    {
        var opts = new Options();
        for (int i = 0; i < args.Length; i++)
        {
            string arg = args[i];
            string? attached = null;       // the VALUE in "--flag=VALUE"
            int eq = arg.IndexOf('=');
            if (arg.StartsWith("--", StringComparison.Ordinal) && eq > 0)
            {
                attached = arg[(eq + 1)..];
                arg = arg[..eq];
            }

            switch (arg)
            {
                case "-h":
                case "--help":
                    opts.Help = true;
                    break;
                case "--dry-run":
                    opts.DryRun = true;
                    break;
                case "--user-id":
                    opts.UserId = TakeValue(arg, attached, args, ref i);
                    break;
                case "--exam-tag":
                    opts.ExamTag = TakeValue(arg, attached, args, ref i);
                    break;
                case "--expire":
                    string number = TakeValue(arg, attached, args, ref i);
                    if (!long.TryParse(number, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out long seconds))
                    {
                        throw Usage($"--expire must be a whole number of seconds, got \"{number}\"");
                    }
                    opts.Expire = seconds;
                    break;
                case "--endpoint":
                    opts.Endpoint = TakeValue(arg, attached, args, ref i);
                    break;
                case "--base-url":
                    opts.BaseUrl = TakeValue(arg, attached, args, ref i);
                    break;
                case "--region":
                    opts.Region = TakeValue(arg, attached, args, ref i);
                    break;
                default:
                    if (arg.Length > 1 && arg.StartsWith('-')) throw Usage($"unknown option {arg}");
                    if (opts.Preset is not null) throw Usage("only one preset file is accepted");
                    opts.Preset = arg;
                    break;
            }
        }

        if (!Paths.ContainsKey(opts.Endpoint))
        {
            throw Usage($"--endpoint must be one of: {string.Join(", ", Paths.Keys.Order())}");
        }
        return opts;
    }

    private static string TakeValue(string flag, string? attached, string[] args, ref int i)
    {
        if (attached is not null) return attached;
        // The next argument is the value. If it looks like another flag, the real value was forgotten
        // (write --flag=--odd-value if a value really starts with two hyphens).
        if (i + 1 >= args.Length || args[i + 1].StartsWith("--", StringComparison.Ordinal))
        {
            throw Usage($"{flag} needs a value");
        }
        return args[++i];
    }

    private static Refusal Usage(string problem) =>
        new($"ProctorioLaunch: {problem}\nRun with --help for usage.");

    private static JsonObject LoadPreset(string path)
    {
        JsonNode? parsed;
        try
        {
            parsed = JsonNode.Parse(File.ReadAllText(path, Encoding.UTF8));
            // System.Text.Json reads nested values lazily, so a problem deep inside the file (the same
            // key twice, a broken \u escape) would only show up when the body is used. Write it out
            // once now, so such a file is refused here (exit 2) instead of failing later.
            ToPrettyJson(parsed);
        }
        catch (Exception ex) when (ex is FileNotFoundException or DirectoryNotFoundException)
        {
            throw new Refusal($"Cannot use {path}: file not found");
        }
        catch (Exception ex)
        {
            // Unreadable file, or not valid JSON.
            throw new Refusal($"Cannot use {path}: {ex.Message}");
        }
        return parsed as JsonObject ?? throw new Refusal($"{path} must contain a JSON object.");
    }

    /// <summary>
    /// Where the requests go. There is no default region: one of these four must be given, and the first
    /// one that is set wins: --base-url, --region, PROCTORIO_BASE_URL, PROCTORIO_REGION.
    /// </summary>
    private static string ResolveBaseUrl(Options opts)
    {
        if (!string.IsNullOrEmpty(opts.BaseUrl)) return CheckBaseUrl(opts.BaseUrl);

        // A --region that is given but blank still counts as given. Otherwise --region "$REGION" with an
        // empty variable would quietly fall back to some other source, and so to some other region.
        string? region = opts.Region;
        string source = "--region";
        if (region is null)
        {
            string? baseFromEnvironment = Environment.GetEnvironmentVariable("PROCTORIO_BASE_URL");
            if (!string.IsNullOrEmpty(baseFromEnvironment)) return CheckBaseUrl(baseFromEnvironment);
            region = Environment.GetEnvironmentVariable("PROCTORIO_REGION");
            source = "PROCTORIO_REGION";
        }
        return BaseUrlForRegion(region, source);
    }

    /// <summary>A full base URL as given (proxy, local test server): trimmed, no trailing slash, http(s) with a host.</summary>
    private static string CheckBaseUrl(string given)
    {
        string baseUrl = given.Trim().TrimEnd('/');
        if (!Uri.TryCreate(baseUrl, UriKind.Absolute, out Uri? uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps)
            || uri.Host.Length == 0)
        {
            throw new Refusal($"--base-url must look like https://host (got \"{given}\").");
        }
        return baseUrl;
    }

    /// <summary>The API host for a region code. "source" names where the code came from, for the message.</summary>
    private static string BaseUrlForRegion(string? region, string source)
    {
        if (string.IsNullOrWhiteSpace(region))
        {
            throw new Refusal(
                "No region given. Pass --region (for example us1 or eu1) or set PROCTORIO_REGION. " +
                "Use the region code your Proctorio contact gave you; " +
                "the regions are listed at https://proctorio.com/developers.");
        }
        string code = region.Trim();
        if (!RegionPattern.IsMatch(code))
        {
            throw new Refusal(
                $"{source} must be a region code such as us1 or eu1, not a host name or URL (got '{code}'). " +
                "Use --base-url for a full URL.");
        }
        return $"https://{code.ToLowerInvariant()}.{ApiDomain}";
    }

    /// <summary>The messages of an exception and the exceptions inside it, without repeating text.</summary>
    private static string Describe(Exception ex)
    {
        var parts = new List<string>();
        for (Exception? e = ex; e is not null; e = e.InnerException)
        {
            if (!parts.Any(p => p.Contains(e.Message, StringComparison.Ordinal))) parts.Add(e.Message);
        }
        return string.Join(": ", parts);
    }

    // ------------------------------------------------------------------------------------------
    // JSON output
    // ------------------------------------------------------------------------------------------

    // System.Text.Json cannot print this body the way the other launchers do: even its "relaxed"
    // mode escapes emoji and a few other characters, and the contract says non-ASCII text stays as
    // it is. So the body is written here: 2-space indent, "key": value, and only the characters
    // JSON requires escaped inside strings (the same output as Python's json.dumps(..., indent=2,
    // ensure_ascii=False)). Numbers and booleans keep the spelling they had in the preset file.
    private static string ToPrettyJson(JsonNode? node)
    {
        var sb = new StringBuilder();
        WriteJson(sb, node, 0);
        return sb.ToString();
    }

    private static void WriteJson(StringBuilder sb, JsonNode? node, int depth)
    {
        switch (node)
        {
            case null:
                sb.Append("null");
                break;
            case JsonObject obj when obj.Count == 0:
                sb.Append("{}");
                break;
            case JsonObject obj:
                sb.Append("{\n");
                int n = 0;
                foreach (KeyValuePair<string, JsonNode?> property in obj)
                {
                    sb.Append(' ', (depth + 1) * 2);
                    WriteString(sb, property.Key);
                    sb.Append(": ");
                    WriteJson(sb, property.Value, depth + 1);
                    sb.Append(++n < obj.Count ? ",\n" : "\n");
                }
                sb.Append(' ', depth * 2).Append('}');
                break;
            case JsonArray arr when arr.Count == 0:
                sb.Append("[]");
                break;
            case JsonArray arr:
                sb.Append("[\n");
                for (int i = 0; i < arr.Count; i++)
                {
                    sb.Append(' ', (depth + 1) * 2);
                    WriteJson(sb, arr[i], depth + 1);
                    sb.Append(i + 1 < arr.Count ? ",\n" : "\n");
                }
                sb.Append(' ', depth * 2).Append(']');
                break;
            case JsonValue value when value.TryGetValue(out string? text):
                WriteString(sb, text);
                break;
            default:
                sb.Append(node.ToJsonString());     // a number or a boolean
                break;
        }
    }

    private static void WriteString(StringBuilder sb, string text)
    {
        sb.Append('"');
        foreach (char c in text)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                case '\b': sb.Append("\\b"); break;
                case '\f': sb.Append("\\f"); break;
                case < ' ': sb.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture)); break;
                default: sb.Append(c); break;
            }
        }
        sb.Append('"');
    }
}

/// <summary>What was asked for on the command line.</summary>
internal sealed class Options
{
    public string? Preset;
    public string? UserId;
    public string? ExamTag;
    public long? Expire;
    public string Endpoint = "candidate";
    public string? BaseUrl;
    public string? Region;     // null only when --region was not given at all
    public bool DryRun;
    public bool Help;
}

/// <summary>One answer from the API: the numbers and text that matter, kept after the HTTP message is gone.</summary>
internal sealed record Reply(int Status, string Body, string? RetryAfter, string? Location);

/// <summary>Thrown when the program refuses to go on for a local reason. The message is shown and the exit code is 2.</summary>
internal sealed class Refusal : Exception
{
    public Refusal(string message) : base(message) { }
}

/// <summary>Removes the API key from any text before it is shown, whatever the text is (a server reply, an error message).</summary>
internal sealed class Redactor
{
    private const string Replacement = "[redacted]";
    private static readonly JsonSerializerOptions RelaxedJson = new()
    {
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };
    private readonly List<string> _secrets = new();

    public void Add(string secret)
    {
        // A server may echo the key inside JSON, where characters such as a quote, a backslash, a
        // slash or a plus sign can appear escaped. Hide those spellings of the key too, not just
        // the raw one.
        string minimal = JsonSerializer.Serialize(secret, RelaxedJson)[1..^1];   // escapes only " and \
        string strict = JsonSerializer.Serialize(secret)[1..^1];                 // also + & < > and so on
        var forms = new[]
        {
            secret, minimal, strict,
            minimal.Replace("/", "\\/", StringComparison.Ordinal),
            strict.Replace("/", "\\/", StringComparison.Ordinal),
        };
        foreach (string form in forms)
        {
            if (form.Length > 0 && !_secrets.Contains(form)) _secrets.Add(form);
        }
    }

    public string Apply(string text)
    {
        foreach (string secret in _secrets)
        {
            text = text.Replace(secret, Replacement, StringComparison.Ordinal);
        }
        return text;
    }
}
