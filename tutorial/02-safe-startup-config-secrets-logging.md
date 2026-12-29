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

### Create the importable skeleton first

Add the following shells before writing the tests. Dummy bodies may be
`raise NotImplementedError`, except constructors that tests need to instantiate
(`Secret` can store its argument in `_value`; `Config` and the filter/formatter
classes only need their declared fields/constructor accepted).

`src/sebastian_telegram/secret.py`:

```python
REDACTED = "<redacted>"

class Secret:
    __slots__ = ("_value",)
    def __init__(self, value: str) -> None:
        self._value = value
    def reveal(self) -> str:
        raise NotImplementedError
    def __repr__(self) -> str:
        raise NotImplementedError
    def __str__(self) -> str:
        raise NotImplementedError
    def __format__(self, spec: str) -> str:
        raise NotImplementedError
    # __eq__ and __hash__ if you want Config equality tests; add tests for them
    # if you implement them.

def scrub(text: str, secret: Secret | None) -> str:
    raise NotImplementedError

def scrub_exception(exc: BaseException, secret: Secret | None) -> str:
    raise NotImplementedError
```

`src/sebastian_telegram/config.py`:

```python
class ConfigError(Exception):
    pass

@dataclass(frozen=True)
class Config:
    token: Secret
    poll_timeout: int
    api_base_url: str

def load_config(env: Mapping[str, str] | None = None) -> Config:
    raise NotImplementedError
```

The private helpers `_read_token`, `_parse_timeout` and the default-path helpers
are not imported by tests; add them while implementing. Tests do import
`Config`, `ConfigError`, and `load_config`.

`src/sebastian_telegram/log.py`:

```python
def log_event(logger: logging.Logger, level: int, event: str, **fields: object) -> None:
    raise NotImplementedError

class RedactTokenFilter(logging.Filter):
    def __init__(self, secret: Secret) -> None:
        ...
    def filter(self, record: logging.LogRecord) -> bool:
        raise NotImplementedError

class KeyValueFormatter(logging.Formatter):
    def __init__(self, secret: Secret) -> None:
        ...
    def format(self, record: logging.LogRecord) -> str:
        raise NotImplementedError

def configure_logging(
    secret: Secret,
    *,
    stream: object | None = None,
    level: int = logging.INFO,
) -> logging.Logger:
    raise NotImplementedError
```

`src/sebastian_telegram/telegram.py`: change `BotApiClient`'s first argument
from `str` to `Secret` (the URL must call `token.reveal()` when you implement
it). Keep the existing `Update`, `TelegramError`, `Telegram`, `get_updates`,
`send_message`, and `_to_update` shapes from Lesson 1.

`src/sebastian_telegram/main.py`: add the async startup seam while keeping
`cli()`:

```python
async def serve(env: Mapping[str, str] | None = None) -> None:
    raise NotImplementedError

def cli() -> None:
    ...  # existing L1 placeholder; replace with startup handling
```

### Tests

Each test below names the test type, the call under test, its setup, and the
assertions:

In `tests/test_config.py`:

- **Unit/config test** — `test_loads_token_poll_timeout_and_base_url`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** a temp token file (`0600`) and an env mapping with
    `SEBASTIAN_TELEGRAM_TOKEN_FILE`; separate cases with
    `POLL_TIMEOUT`/`API_BASE_URL` unset and set.
  - **Assert:** returns a `Config`; `config.token.reveal()` is the stripped
    token; timeout and base URL match the provided values, or their defaults
    (`30`, `https://api.telegram.org`) when unset.
- **Unit/config test** — `test_a_token_is_never_shown_by_repr_or_str`.
  - **Call under test:** `repr(config)`, `str(config.token)`,
    `f"{config.token}"`.
  - **Setup:** a valid `Config` from `load_config(env=...)`.
  - **Assert:** none of the rendered strings contain the token value, and each
    contains `<redacted>`.
- **Unit/config test** — `test_missing_token_file_fails_loudly`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** env pointing at a path that does not exist.
  - **Assert:** raises `ConfigError` whose message mentions the token file path.
- **Unit/config test** — `test_token_file_with_group_or_other_bits_fails_loudly`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** parameterise token file modes `0644`, `0640`, `0604`, `0602`,
    plus passing cases `0600` and `0400`.
  - **Assert:** bad modes raise `ConfigError` mentioning permissions and
    `chmod 600`; `0600`/`0400` return a `Config`.
- **Unit/config test** — `test_empty_token_file_fails_loudly`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** `0600` token file containing only whitespace.
  - **Assert:** raises `ConfigError`.
- **Unit/config test** — `test_default_token_path_uses_home_and_xdg_config_home`.
  - **Call under test:** `load_config(env=...)` with no explicit token file.
  - **Setup:** one case with only `HOME` and a token file at
    `$HOME/.config/sebastian-telegram/token`; one with `XDG_CONFIG_HOME` set
    and the token file under it.
  - **Assert:** each resolves the expected default path and loads the token.
- **Unit/config test** — `test_invalid_poll_timeout_fails_loudly`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** parameterise `SEBASTIAN_TELEGRAM_POLL_TIMEOUT` as `"abc"`,
    `"-1"`, and `"0"`.
  - **Assert:** `"abc"`/`"-1"` raise `ConfigError`; `"0"` returns
    `poll_timeout == 0`.
- **Unit/config test** — `test_api_base_url_trailing_slash_is_tolerated_or_normalised`.
  - **Call under test:** `load_config(env=...)` / client URL building.
  - **Setup:** env with `API_BASE_URL` ending in `/`.
  - **Assert:** pin your convention (the reference strips the trailing slash in
    the adapter).

In `tests/test_logging.py`:

- **Unit/secret test** — `test_secret_never_renders_its_value`.
  - **Call under test:** `repr`, `str`, f-string, and `format(secret, "")` on
    `Secret(token)`.
  - **Setup:** one constructed `Secret` around a chosen token string.
  - **Assert:** every rendering equals/contains `<redacted>` and never the
    token.
- **Unit/secret test** — `test_scrub_removes_the_token_from_urls_and_exception_text`.
  - **Call under test:** `scrub(text, secret)`.
  - **Setup:** text containing `https://.../bot<token>/getUpdates` and token
    text.
  - **Assert:** result contains no token and replaces it with `<redacted>`.
- **Unit/secret test** — `test_scrub_exception_has_one_structured_shape`.
  - **Call under test:** `scrub_exception(ValueError("boom " + token), secret)`.
  - **Setup:** a `ValueError` whose message embeds the token.
  - **Assert:** exactly `"ValueError: boom <redacted>"`.
- **Unit/logging test** — `test_log_lines_are_key_value_on_one_line`.
  - **Call under test:** `configure_logging(secret, stream=StringIO())` then
    `log_event(...)`.
  - **Setup:** a fresh `io.StringIO` stream and a logger from
    `configure_logging`.
  - **Assert:** output line contains `ts=`, `level=`, `event=`, the field
    values, and exactly one trailing newline.
- **Unit/logging test** — `test_token_is_redacted_from_log_lines`.
  - **Call under test:** log an event/message embedding the token through the
    configured logger.
  - **Setup:** `configure_logging(secret, stream=StringIO())`.
  - **Assert:** the token is absent from the captured line.
- **Unit/logging test** — `test_filter_redacts_records_logged_through_a_handler`.
  - **Call under test:** a logging handler with `RedactTokenFilter(secret)`
    handling a `LogRecord` embedding the token.
  - **Setup:** construct a handler/filter or use the configured logger with a
    record whose message contains the token.
  - **Assert:** the record message no longer contains the token after filtering.

In `tests/test_telegram_adapter.py` (extending Lesson 1's HTTP-boundary
`MockTransport` tests):

- **HTTP-boundary error test (`BotApiClient` + `MockTransport`)** —
  `test_transport_errors_never_leak_the_token_even_via_a_request_url`.
  - **Call under test:** `client.get_updates(...)` / `send_message(...)` where
    the `MockTransport` handler raises a transport error carrying the full
    request URL (e.g. `httpx.ConnectError(..., request=request)`).
  - **Setup:** `BotApiClient(Secret(token), base_url,
    client=AsyncClient(transport=MockTransport(handler)))`.
  - **Assert:** the raised `TelegramError` contains no token.
- **HTTP-boundary error test (`BotApiClient` + `MockTransport`)** —
  `test_api_errors_are_scrubbed_too`.
  - **Call under test:** `client.get_updates(...)` / `send_message(...)` with
    an `ok: false` response whose `description` embeds the token.
  - **Setup:** `MockTransport` returning the error envelope.
  - **Assert:** the raised `TelegramError` message scrubs the token.
- **Update of Lesson 1 test:** in the transport-error test, assert the token is
  absent instead of expecting the URL/token in the error.

In `tests/test_startup.py` (minimal for now; expanded in L12):

- **CLI boundary test** —
  `test_cli_exits_non_zero_with_a_clear_message_on_misconfiguration`.
  - **Call under test:** `cli()` with `os.environ` monkeypatched to a missing
    token file (or a bad env).
  - **Setup:** capture `sys.stderr`; run `cli()` once.
  - **Assert:** `SystemExit` with code 1; stderr contains
    `sebastian-telegram: <message>` mentioning the token file; no traceback.

Run the tests; the new ones collect and fail inside their bodies
(`NotImplementedError`/assertions) because the secret, logging, config and
scrubbing behaviour is not implemented yet.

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
