# L2 — Safe startup: config, secrets, logging

**Depth:** D (security boundaries, logging, startup validation)
**Reference:** `fe8708f` — `config.py`, `secret.py`, `log.py`; tests
`test_config.py`, `test_logging.py`; scrubbing hardened in `92c9064`

## Why this step

You just watched the bot token appear in a console error because the Bot API
URL contains it. The bridge is a long-running service started unattended, so
two rules apply from here on:

1. Misconfiguration fails at startup with a clear message, not on the first
   message hours later.
2. The token never leaves its file — except in the request URL to Telegram —
   and never appears in logs, exception text, reprs, argv or child processes.

This lesson replaces Lesson 1's naive token handling and raw error printing
with a validated `Config`, a `Secret` wrapper, scrubbed errors, and structured
logging with a redaction backstop.

## Concepts in depth

### The token's home: a `600` file, not an environment variable

Why not keep `SEBASTIAN_TELEGRAM_TOKEN`?

- Environment variables are inherited by every child process; the bridge spawns
  `pi` later, so a token in the environment would leak into the agent's
  environment.
- Environment is visible in `/proc/<pid>/environ` to the same user and in
  systemd unit/env files, which are often world-readable.
- Env values also show up in crash dumps and diagnostic output.

So the token lives in a dedicated file, named by
`SEBASTIAN_TELEGRAM_TOKEN_FILE`, defaulting to
`$XDG_CONFIG_HOME/sebastian-telegram/token` (or
`$HOME/.config/sebastian-telegram/token`). Startup rules:

- The file must exist and be readable.
- It must be non-empty after `.strip()`.
- It must have **no group/other permission bits**: `mode & 0o077 == 0`. Modes
  `0600` and `0400` pass; `0640` and `0644` are refused with a message telling
  the operator to run `chmod 600 <path>`.

Why check permissions? On a multi-user host or shared backup, a readable token
file is a credential leak. Failing fast makes the operator fix it before the
service ever polls.

### Configuration grows with the code

At this lesson the package only knows about Telegram, so `Config` contains
only what exists now:

| Variable | Default | Meaning |
|---|---|---|
| `SEBASTIAN_TELEGRAM_TOKEN_FILE` | `$XDG_CONFIG_HOME/sebastian-telegram/token` | Bot token, mode `600` |
| `SEBASTIAN_TELEGRAM_POLL_TIMEOUT` | `30` | Long-poll timeout in seconds |
| `SEBASTIAN_TELEGRAM_API_BASE_URL` | `https://api.telegram.org` | Bot API base URL |

Later lessons add fields when they need them rather than up front:
`vault_dir`/`pi_bin` in L3, `allowlist` in L4, `state_dir`/`state_path` in L7.
That keeps each lesson honest about what the system currently needs.

Validation rules now:

- `HOME` and `XDG_CONFIG_HOME` resolve the default token path; accept an
  explicit env mapping so tests don't touch the real environment.
- Poll timeout must be a non-negative integer.
- Misconfiguration raises a dedicated `ConfigError`; `cli()` prints
  `sebastian-telegram: <message>` to stderr and exits 1, no traceback.

A frozen dataclass `Config` holds parsed values. The token is a `Secret`, not
a bare `str`.

### A secret that refuses to print

```python
class Secret:
    __slots__ = ("_value",)
    def reveal(self) -> str: ...
    def __repr__(self) -> str: return REDACTED
    def __str__(self) -> str: return REDACTED
    def __format__(self, spec: str) -> str: return REDACTED
```

Why a wrapper instead of discipline:

- `print(config)`, `repr(config)`, f-strings, a failed assert's diff, or a log
  record containing a `Config` would otherwise print the token.
- A dataclass's auto-generated `__repr__` calls `repr` on fields; with a
  `Secret` field, the token is redacted automatically.
- `reveal()` is the only way to get the value, so every place that touches the
  real token is greppable and auditable. The only legitimate call sites are
  building the Bot API URL and comparing configs in tests.

`__slots__` also prevents accidental attribute scattering. If your tests
compare `Config` objects, implement `__eq__` and `__hash__` on `Secret` so
equality compares the secret values while rendering stays redacted.

### Scrubbing at the boundary

HTTP libraries include request URLs in exception text. The adapter is the
boundary that sees them, so it must scrub before anything escapes:

- `scrub(text, secret)` replaces every occurrence of the secret value with
  `<redacted>`.
- `scrub_exception(exc, secret)` returns one shape:
  `"<Type>: <message>"`, scrubbed. All logs and user-visible error notices use
  this shape.
- `BotApiClient` takes a `Secret`, builds URLs via `reveal()`, and scrubs:
  - API error descriptions before raising `TelegramError`;
  - transport exception text before raising `TelegramError`;
  - any error log fields.
- `TelegramError`'s message is therefore safe to log or include in a reply.

The logging filter is a **last line of defence**, not the primary mechanism.
Scrubbing at the adapter is primary because it also protects exception text
that never passes through a logger (e.g. a notice sent back to Telegram).

### Structured logging with a redaction backstop

Log one line per event, `key=value` fields, to stderr (which systemd routes to
the journal later):

```text
ts=2026-11-01T12:00:00.000+00:00 level=info event=poll_failed error=...
```

Design points:

- `log_event(logger, level, event, **fields)` builds
  `event=<name> key=value ...`. Callers never pass message text or prompts;
  log only IDs, counts, session names, and already-scrubbed errors.
- `KeyValueFormatter` adds the ISO-8601 UTC timestamp (`ts=`) and lowercase
  level (`level=`), then scrubs the whole rendered body against the token.
- `RedactTokenFilter` rewrites any `LogRecord` message containing the token
  before it reaches a handler. It catches third-party loggers or a missed
  f-string. It does **not** make leaking okay upstream.
- `configure_logging(secret, *, stream=None, level=INFO)` installs the handler
  on the `sebastian_telegram` logger, clears previous handlers, sets
  `propagate=False`, and returns the logger. Tests pass an `io.StringIO`
  stream and inspect output.

Why `key=value` one-liners? They are greppable in `journalctl -u`, parseable
without a logging stack, and naturally discourage multi-line dumps of secrets
or prompt text. The field order is stable only per call; don't build parsers
that depend on field order.

### Startup failure shape

`cli()` must:

1. `asyncio.run(serve())` (or equivalent),
2. catch `ConfigError` at the boundary,
3. write `sebastian-telegram: <message>` to stderr,
4. raise `SystemExit(1)` so systemd sees a failed start (and the operator sees
   a readable line, not a Python traceback).

At this lesson `serve()` loads config, configures logging and runs the echo
loop from Lesson 1 with the safe adapter. The echo loop is throwaway; L4
replaces it with the bridge.

## Write these failing tests first

In `tests/test_config.py`:

- `test_loads_token_poll_timeout_and_base_url` — a valid env produces a
  `Config`; `config.token.reveal()` is the stripped token;
  `poll_timeout`/`api_base_url` match (including defaults when unset).
- `test_a_token_is_never_shown_by_repr_or_str` — `repr(config)`,
  `str(config.token)`, and `f"{config.token}"` contain no token value, and
  show `<redacted>`.
- `test_missing_token_file_fails_loudly` — `ConfigError` mentioning the token
  file.
- `test_token_file_with_group_or_other_bits_fails_loudly` — parameterise
  `0644`, `0640`, `0604`, `0602`; assert `ConfigError` mentions permissions and
  `chmod 600`. `0600` and `0400` pass.
- `test_empty_token_file_fails_loudly` — whitespace-only content raises.
- `test_default_token_path_uses_home_and_xdg_config_home` — with only `HOME`,
  resolves `$HOME/.config/sebastian-telegram/token`; with `XDG_CONFIG_HOME`
  set, uses that instead.
- `test_invalid_poll_timeout_fails_loudly` — `"abc"` and `"-1"` raise;
  `"0"` is allowed.
- `test_api_base_url_trailing_slash_is_tolerated_or_normalised` — decide and
  pin your convention (reference strips trailing `/` in the adapter).

In `tests/test_logging.py`:

- `test_secret_never_renders_its_value` — repr, str, f-string and
  `format(secret, "")` all render `<redacted>`.
- `test_scrub_removes_the_token_from_urls_and_exception_text` —
  `scrub(f"https://.../bot{token}/getUpdates", secret)` contains no token.
- `test_scrub_exception_has_one_structured_shape` —
  `scrub_exception(ValueError("boom " + token), secret)` is
  `"ValueError: boom <redacted>"`.
- `test_log_lines_are_key_value_on_one_line` — configure logging to a
  `StringIO`, log an event, assert `ts=`, `level=`, `event=`, field values and
  exactly one trailing newline.
- `test_token_is_redacted_from_log_lines` — a message embedding the token
  comes out without it, even if the caller forgot to scrub.
- `test_filter_redacts_records_logged_through_a_handler` — a handler with
  `RedactTokenFilter` rewrites a record; the original record no longer carries
  the token.

In `tests/test_telegram_adapter.py` (extending Lesson 1's tests):

- `test_transport_errors_never_leak_the_token_even_via_a_request_url` — make
  the client/server return or raise an error whose text embeds the full URL;
  assert the raised `TelegramError` contains no token.
- `test_api_errors_are_scrubbed_too` — an `ok: false` description containing
  the token is scrubbed before raising.
- Update the Lesson 1 naive test to assert no URL/token leak instead of
  expecting it.

In `tests/test_startup.py` (minimal for now; expanded in L12):

- `test_cli_exits_non_zero_with_a_clear_message_on_misconfiguration` — run
  `cli()` with a bad environment (missing token file), capture stderr, assert
  `SystemExit(1)`, a message mentioning the token file, and no traceback.

Run the tests; the new ones fail because `secret.py`, `log.py`, the validated
config and the scrubbing do not exist yet.

## Build it

- `config.py`:
  - `ConfigError`, frozen `Config` with `token: Secret`, `poll_timeout: int`,
    `api_base_url: str`.
  - `load_config(env: Mapping[str, str] | None = None) -> Config`; read
    `os.environ` by default.
  - `_read_token(path)` with existence, readability, permission, empty checks.
  - `_parse_timeout` and default path helpers using the passed env (`HOME`,
    `XDG_CONFIG_HOME`) — don't rely on `Path.home()` alone in tests.
- `secret.py`: `REDACTED`, `Secret` (`reveal`, redacted renderers, plus
  equality/hash if your tests compare `Config`s), `scrub`, `scrub_exception`.
- `log.py`: `log_event`, `RedactTokenFilter`, `KeyValueFormatter`,
  `configure_logging(secret, *, stream=None, level=INFO)`.
- `telegram.py`:
  - `BotApiClient` takes `Secret`; URL construction calls `reveal()`.
  - One `TelegramError` type whose message is scrubbed everywhere it is built.
  - Remove the naive URL-containing error message.
- `main.py`:
  - `serve(env: Mapping[str, str] | None = None)` loads config, configures
    logging, runs the echo loop.
  - `cli()` catches `ConfigError`, prints the error, exits 1.
  - The echo loop logs `poll_failed` via `log_event` instead of raw printing;
    it still echoes; it still uses the naive single-attempt adapter (retries in
    L6).

## Verify

### Automated

`pytest tests/test_config.py tests/test_logging.py tests/test_telegram_adapter.py tests/test_startup.py`
green.

### Live check

1. Create a temp token file with wrong mode and run:

   ```bash
   printf '123:abc' > /tmp/tok && chmod 644 /tmp/tok
   SEBASTIAN_TELEGRAM_TOKEN_FILE=/tmp/tok .venv/bin/sebastian-telegram
   echo "exit=$?"
   ```

   Expect a clear permission error, the `chmod 600` hint, and `exit=1`.

2. `chmod 600 /tmp/tok` and trigger the same deliberate failure as in L1
   (wrong token or unreachable base URL). The error/log line must name the
   method and status without the token; search the console output for the
   token value and confirm it does not appear.

3. Run against the real bot with the token file: the echo loop still works,
   and stderr lines are single `ts=... level=... event=...` lines.

## If you get stuck

- Permission rule: `path.stat().st_mode & 0o077` is the whole test; no need to
  inspect individual `stat` constants.
- `Secret` in a dataclass: check the generated `repr(config)` includes
  `<redacted>`, not the value. If your `Secret.__repr__` returns a non-string
  or raises, `repr(config)` breaks.
- Building a URL from a `Secret`: you must call `.reveal()` exactly at the HTTP
  boundary; if you keep `_url` returning the secret-laden string, make sure the
  adapter never logs or re-raises it unscrubbed.
- Tests touching real paths: pass `env={`HOME": str(tmp_path)}` to `load_config`
  and keep token files under `tmp_path`; don't mutate `os.environ` unless a
  test is specifically about `cli()`.
- On a read-only directory test, note that root can still write there; this
  lesson doesn't have state-dir checks yet.

## Reference

`fe8708f` — `src/sebastian_telegram/{config,secret,log,main}.py`,
`tests/{test_config,test_logging}.py`. Scrubbing/URL handling fixes in
`92c9064` and `b46af86`.
