# L1 — Safe startup: config, secrets, logging

**Depth:** C (reliability/security)
**Reference:** `fe8708f` — `config.py`, `secret.py`, `log.py`; tests
`test_config.py`, `test_logging.py`

## Why this step

The bot token is a live credential and the bridge is a long-running service
started by systemd, often unattended. Two rules from the first line of code:

1. Misconfiguration fails at startup with a clear message, not on the first
   message hours later.
2. The token never leaves its file — except in the request URL to Telegram —
   and never appears in logs, exception text, reprs, argv or child processes.

## Concepts

### Configuration from the environment

All settings come from environment variables, with XDG-friendly defaults
computed relative to `HOME`:

| Variable | Default |
|---|---|
| `SEBASTIAN_TELEGRAM_TOKEN_FILE` | `$XDG_CONFIG_HOME/sebastian-telegram/token` (or `~/.config/...`) |
| `SEBASTIAN_TELEGRAM_ALLOWLIST` | required, comma-separated integers |
| `SEBASTIAN_TELEGRAM_STATE_DIR` | `$XDG_STATE_HOME/sebastian-telegram` (or `~/.local/state/...`) |
| `SEBASTIAN_TELEGRAM_STATE_PATH` | `<STATE_DIR>/state.json` |
| `SEBASTIAN_TELEGRAM_VAULT_DIR` | `~/vault` |
| `SEBASTIAN_TELEGRAM_PI_BIN` | `pi` |
| `SEBASTIAN_TELEGRAM_POLL_TIMEOUT` | `30` |
| `SEBASTIAN_TELEGRAM_API_BASE_URL` | `https://api.telegram.org` |

Validation rules:

- Token file must exist, be readable, non-empty after stripping, and have **no
  group/other permission bits** (`mode & 0o077 == 0`). Refuse with the `chmod
  600` suggestion.
- The allowlist must not be missing/empty, must have no empty entries, and
  every entry must parse as an integer. It becomes a `frozenset[int]`.
- The parent directory of the state path must be creatable and writable
  (probe with a temp file). Create it with mode `0700`.
- Poll timeout must be a non-negative integer.
- Misconfiguration raises a dedicated `ConfigError`; `cli()` prints
  `sebastian-telegram: <message>` to stderr and exits 1.

A frozen dataclass `Config` holds the parsed values. The token is a `Secret`
value, not a bare `str`.

### A secret that refuses to print

```python
class Secret:
    __slots__ = ("_value",)
    # __repr__, __str__, __format__ all return "<redacted>"
    # reveal() is the explicit way to get the real value
```

Why a wrapper instead of discipline: `f"{config}"`, `repr(config)`, a
traceback in a test diff, or a log record containing a config object can never
accidentally print the token. Only `reveal()` exposes it, so every call site is
easy to audit.

Also provide two helpers:

- `scrub(text, secret)` — replace the secret value with `<redacted>`.
- `scrub_exception(exc, secret)` — return `"<Type>: <message>"` with the
  message scrubbed. All later error reporting uses this one shape.

### Structured logging with a redaction backstop

Log one line per event, `key=value` fields, to stderr (which systemd routes to
the journal):

```text
ts=2026-11-01T12:00:00.000+00:00 level=info event=turn_start chat=7 update=42 session=tg-7
```

- Callers use a helper like `log_event(logger, level, event, **fields)`. Message
  text, prompts and stderr tails must not be logged as fields except where
  explicitly scrubbed (the reference logs a scrubbed tail on failures).
- The formatter adds `ts=` and `level=`, and scrubs the whole body as a final
  pass.
- A `logging.Filter` (`RedactTokenFilter`) rewrites any record that mentions
  the token, as a last line of defence for third-party loggers.

## Write these failing tests first

In `tests/test_config.py`:

- `test_loads_token_allowlist_and_paths` — a valid env produces a `Config` with
  the token revealed, allowlist as a frozenset of ints, and the provided paths.
- `test_token_is_never_shown_in_repr` — `repr(config)` and `str(config.token)`
  do not contain the token value.
- `test_missing_token_file_fails_loudly` — raises `ConfigError` mentioning the
  token file.
- `test_token_file_with_group_or_other_bits_fails_loudly` — modes like `0644`
  and `0640` raise; `0600` and `0400` pass.
- `test_invalid_allowlist_fails_loudly` — parameterise: missing, empty, `"42,nope"`,
  `"42,,43"`.
- `test_unwritable_state_directory_fails_loudly` — point the state dir/path
  under a path whose parent is a file or read-only dir.
- `test_defaults_come_from_environment_paths` — with only `HOME`,
  `XDG_CONFIG_HOME`/`XDG_STATE_HOME` etc., the default paths resolve as in the
  table.
- `test_state_path_is_configurable_while_state_dir_stays_its_default_parent` —
  an explicit state path is used, and writability is checked on *its* parent.
- `test_state_directory_is_created_private` — created state dir has mode
  `0700`.

In `tests/test_logging.py`:

- `test_secret_never_renders_its_value` — repr, str and f-string all show
  `<redacted>`.
- `test_token_is_redacted_from_log_lines` — logging a string containing the
  token produces a line without the token.
- `test_log_lines_are_key_value_on_one_line` — formatter output has `ts=`,
  `level=`, `event=` and no newline inside the message.
- `test_filter_redacts_records_logged_through_any_handler` — a handler with the
  filter scrubs a record whose message embeds the token.
- `test_exception_text_has_one_scrubbed_shape` — `scrub_exception` returns
  `Type: message` with the token removed.

## Build it

- `config.py`: `ConfigError`, frozen `Config`, `load_config(env=None)` reading
  `os.environ` by default. Keep path helpers testable by passing `env` explicitly.
- `secret.py`: `Secret`, `REDACTED`, `scrub`, `scrub_exception`.
- `log.py`: `log_event`, `RedactTokenFilter`, `KeyValueFormatter`,
  `configure_logging(secret, *, stream=None, level=INFO)`.
- Wire `cli()` in `main.py` so `ConfigError` is caught and exits 1 with the
  message. Do not start polling yet.

## Verify

- `pytest` green for config and logging.
- Manual check:
  ```bash
  chmod 644 /tmp/tok && echo '123:abc' > /tmp/tok
  SEBASTIAN_TELEGRAM_TOKEN_FILE=/tmp/tok SEBASTIAN_TELEGRAM_ALLOWLIST=7 \
    .venv/bin/sebastian-telegram; echo "exit=$?"
  ```
  Expect a clear permission error and `exit=1`. `chmod 600 /tmp/tok` and a
  missing allowlist should produce the matching message.

## If you get stuck

- `SECRET` equality/hashing: useful if you ever compare configs in tests; not
  required beyond basic behaviour.
- Permission check: `path.stat().st_mode & 0o077` is the whole rule; no
  need to parse `stat` constants.
- On a read-only directory in tests, note that root can still write there; make
  the test path a regular file instead, or skip if running as root.

## Reference

`fe8708f` — `src/sebastian_telegram/{config,secret,log,main}.py`,
`tests/{test_config,test_logging}.py`.
