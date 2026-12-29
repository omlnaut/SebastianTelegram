# L12 — Real-process restart test & startup seam

**Depth:** D (testing)
**Reference:** `d21452e` (#10), fix `b46af86` —
`tests/test_service_restart.py`, `tests/test_startup.py`; `main.py`

## Why this step

All tests so far drive `Bridge` in-process with fake ports. That proves the
core, not the service. Two wiring guarantees remain unproven:

1. **Startup failure path**: the real entrypoint (`cli()` → `serve()` →
   `load_config()`/`build_service()`) catches misconfiguration before polling
   and exits 1 with a clear message. Testing `load_config()` alone does not
   prove the service handles it the way systemd starts it.
2. **Restart contract**: after a SIGKILL, a new process starts against the same
   env and state, reads the fake Bot API, answers the next message, and logs
   no token. The unit later promises `Restart=always` + `RestartSec=5`; this
   lesson proves the application half without relying on systemd. It is also
   the one place where an in-process `httpx.MockTransport` cannot help: the
   child process opens real sockets, so the test needs a real local HTTP
   stand-in.

## Concepts

### Why a real subprocess

In-process tests share event loop, memory and `sys.argv`. The real deployment
is a separate OS process started from an environment file, with:

- a real `httpx` client talking HTTP to the configured `API_BASE_URL`,
- a real `SubprocessPi` spawning the fake `pi` executable with fixture output,
- stdin closed, stdout/stderr redirected to a log file (standing in for
  journald),
- state on disk,
- a token that must never appear in the log.

Use `subprocess.Popen([sys.executable, "-m", "sebastian_telegram"], cwd=ROOT,
env=env, stdin=DEVNULL, stdout=log, stderr=log, start_new_session=True)`.
Running `python -m sebastian_telegram` exercises `__main__` → `cli()` → `serve()`
→ `build_service()` with real adapters selected by the environment — the same
path the systemd unit starts.

### Startup tests through `serve()` / `cli()`

In-process, pass an explicit env mapping to `serve(env)` (the signature takes
`env: Mapping[str, str] | None = None`):

- missing token file,
- token file with loose mode (e.g. `0644`),
- invalid allowlist,
- unwritable state directory,

each raises `ConfigError` before any poll or spawn. And `cli()` (or invoking it
with a bad env) exits non-zero with the message on stderr, not a traceback.
Monkeypatch `os.environ` or call `cli` with a bad environment as appropriate.

This pins the property "misconfiguration fails at startup, before
`getUpdates`". Keep `build_service` as the only composition path so these
tests cover production wiring.

### The local fake Bot API for the restart test

Because the bridge runs in a separate process, earlier in-process fakes do not
apply. `tests/test_service_restart.py` embeds a tiny threaded
`http.server.ThreadingHTTPServer` stand-in (this replaces the `MockTransport`
handlers from earlier lessons for this test only):

- binds `127.0.0.1:0`, exposes `base_url` = `http://127.0.0.1:<port>`;
- `getUpdates` returns queued messages as a list using the Bot API envelope
  (`{"ok": true, "result": [...]}`) or empty after a short wait, and counts
  calls (`update_calls`);
- `sendMessage` records the parsed JSON body (`answers`), returns `ok: true`;
- `add_message(chat_id, text, message_id)` queues a message for the next
  `getUpdates`;
- an envelope the bridge's real `BotApiClient` accepts, so HTTP, URL building,
  JSON parsing and token handling are all real.

### The restart scenario

Important detail from first-start backlog discard (L7): a process with no
state drains the backlog with a zero-timeout poll, then starts long polling.
So a test that starts a fresh bridge must wait for **two** `getUpdates` calls
(drain + first serving poll) before adding a message; otherwise the message may
be discarded as backlog.

Test flow:

1. Create an env for the service pointing at the fake Bot API, a temp state
   path, a temp vault dir, `SEBASTIAN_TELEGRAM_PI_BIN` set to the fake `pi`
   script (executable, with `FAKE_PI_FIXTURE` pointing at `final_text.jsonl`,
   and maybe `FAKE_PI_RECORD`), and allowlist `7`; token file `600` with token
   `123:abc`.
2. Start process 1 with stdout/stderr appended to a log file.
3. Wait until `update_calls >= 2`. Add a message `hello`, id 41. Wait for one
   answer. Assert `text == ANSWER` (`The answer is _this_ and `that_.`) and
   `reply_to_message_id == 41`.
4. `first.kill()` (SIGKILL) and wait. Record `killed_at = monotonic()`.
5. Wait 5 s (the `RestartSec` the L13 unit will ship; keep the budget
   assertion `<= 10` s, and L13 switches this to reading the unit's value).
6. Start process 2 against the same env/state/log file. Its persisted frontier
   exists, so it does **not** discard; still wait for it to poll past startup.
   Add message id 42. Wait for a second answer.
7. Assert second answer text and `reply_to_message_id == 42`, total elapsed
   from kill to answer `<= 10 s`.
8. Read the log file and assert: the token is absent; `event=turn_start` is
   present; `chat=7` and `session=tg-7` appear. (The log carries ids and
   session/prefixed keys, never the prompt text.)

Use a `wait_for(predicate, timeout, description)` helper that polls with short
sleeps and fails with a useful message on timeout. Make sure cleanup always
kills any surviving process and closes the log/server.

### Fake `pi` environment inheritance

`SubprocessPi` inherits `os.environ` and merges its configured `env`; the env
for the service process in this test includes `FAKE_PI_FIXTURE` etc., so the
fake `pi` spawned by the service sees them. That gives a real process tree:
bridge process → `pi` subprocess → fixture output.

## Write these failing tests first

### Create the test structure first

There are no new production classes in this lesson, but the tests bind to the
startup seam and the real-process entrypoint, so confirm these existing shapes
before writing tests:

- `src/sebastian_telegram/main.py`: `async def serve(env: Mapping[str, str] |
  None = None) -> None` (accepts an explicit env mapping and raises
  `ConfigError` before polling when configuration is bad), `build_service(...)`
  (the only composition path), and `cli() -> None` (catches `ConfigError`,
  prints `sebastian-telegram: <message>` to stderr, raises `SystemExit(1)`).
- `src/sebastian_telegram/__main__.py`: calls `cli()`, so
  `sys.executable -m sebastian_telegram` runs the same path as the console
  script.
- `tests/bin/fake_pi.py` (from L3) is executable with a working shebang (or
  is invoked through a wrapper you also put in `service_env`); the fixtures
  from L3 remain in `tests/fixtures/`.
- `load_config(env)` and `ConfigError` are importable from
  `sebastian_telegram.config`.

Create these test helpers before the tests (they are test assets):

- `tests/test_startup.py`: `env_for(tmp_path, token_mode=0o600, **overrides)
  -> dict[str, str]` producing one valid env; each test breaks exactly one bit.
- `tests/test_service_restart.py`: embedded threaded HTTP server
  `FakeBotApi` using `http.server.ThreadingHTTPServer` on `127.0.0.1:0`, with
  `base_url`, `add_message(chat_id, text, message_id)`, `answers`,
  `update_calls`, and start/stop (cleanup calls `shutdown()` +
  `server_close()`).
- `service_env(tmp_path, base_url) -> dict[str, str]`: writes a token file
  mode `600` with token `123:abc`; sets `FAKE_PI_FIXTURE`,
  `FAKE_PI_RECORD`, `SEBASTIAN_TELEGRAM_API_BASE_URL=base_url`,
  `SEBASTIAN_TELEGRAM_STATE_DIR` or `_STATE_PATH`,
  `SEBASTIAN_TELEGRAM_PI_BIN` to the executable fake `pi`, allowlist `7`, and a
  small poll timeout (e.g. `1`).
- `wait_for(predicate, timeout, description)` polling with short sleeps and a
  useful timeout failure message.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

In `tests/test_startup.py` (startup-seam tests: real `serve()`/`cli()` called
in-process with an explicit env; no subprocess):

- **Startup seam test (`serve`)** —
  `test_a_missing_token_file_stops_the_service_before_it_polls`.
  - **Call under test:** `await serve(env)` (or `asyncio.run(serve(env))`).
  - **Setup:** `env_for(tmp_path)` with the token file path removed/missing.
  - **Assert:** raises `ConfigError` matching `"token file"`; no `getUpdates`
    is attempted.
- **Startup seam test (`serve`)** —
  `test_a_loose_token_file_stops_the_service_before_it_polls`.
  - **Call under test:** `await serve(env)`.
  - **Setup:** `env_for(tmp_path, token_mode=0o644)`.
  - **Assert:** raises `ConfigError` matching `"permission"`.
- **Startup seam test (`serve`)** —
  `test_an_invalid_allowlist_stops_the_service_before_it_polls`.
  - **Call under test:** `await serve(env)`.
  - **Setup:** `env_for(..., SEBASTIAN_TELEGRAM_ALLOWLIST="42,nope")`.
  - **Assert:** raises `ConfigError`.
- **Startup seam test (`serve`)** —
  `test_an_unwritable_state_directory_stops_the_service_before_it_polls`.
  - **Call under test:** `await serve(env)`.
  - **Setup:** `env_for` with the state parent path pointing at a regular file.
  - **Assert:** raises `ConfigError`.
- **CLI boundary test (`cli`)** —
  `test_cli_exits_non_zero_with_a_clear_message_on_misconfiguration`.
  - **Call under test:** `cli()` with `os.environ` monkeypatched to a missing
    token file (or equivalent bad env).
  - **Setup:** capture `sys.stderr`.
  - **Assert:** raises `SystemExit` code 1; stderr has `sebastian-telegram:`
    message mentioning the token file; no `Traceback`.

In `tests/test_service_restart.py` (real-process integration test: starts
`python -m sebastian_telegram` against the local threaded fake Bot API and
fake `pi` subprocess; real sockets/processes/state file):

- **Real-process integration test** —
  `test_a_sigkilled_bridge_is_back_within_ten_seconds_and_answers_the_next_message`.
  - **Call under test:** process 1 = `subprocess.Popen([sys.executable, "-m",
    "sebastian_telegram"], cwd=ROOT, env=service_env(...),
    stdin=DEVNULL, stdout=log, stderr=log, start_new_session=True)`; after
    SIGKILL, process 2 with the same env/state/log file.
  - **Setup:** `FakeBotApi` + `service_env` with shared temp state and
    `FAKE_PI_FIXTURE=final_text.jsonl`; wait for process 1 to make **two**
    `getUpdates` calls (startup backlog drain + first serving poll) before
    adding message `hello` id 41; wait for one answer; `first.kill()` (SIGKILL)
    and wait; wait the restart budget (5 s, or L13's parsed `RestartSec`; assert
    <=10 s); start process 2; wait for its poll; add message id 42; wait for a
    second answer.
  - **Assert:** first answer `text == "The answer is _this_ and `that_."` and
    `reply_to_message_id == 41`; second answer has same expected text and
    `reply_to_message_id == 42`; kill-to-second-answer elapsed `<= 10 s`; log
    contains no token, contains `event=turn_start`, `chat=7`, and
    `session=tg-7`.
- **Real-process integration test (optional smaller harness check)** —
  `test_the_bridge_answers_a_message_over_real_http`.
  - **Call under test:** one `python -m sebastian_telegram` process against
    `FakeBotApi`.
  - **Setup:** `service_env` with `final_text.jsonl`; wait for two
    `getUpdates` calls; add message; wait for answer.
  - **Assert:** answer text/reply id are correct and the log contains no token.

Once L13 writes the systemd unit, change the sleep to parse `RestartSec` from
`deploy/systemd/sebastian-telegram.service` (via a small unit-reading helper)
and assert it is `<= 10`.

## Build it

- Ensure `serve(env: Mapping[str, str] | None = None)` takes an explicit env
  mapping and passes it to `load_config(env)`, and `build_service` is the only
  wiring path. `__main__.py` calls `cli()`.
- `cli()` must catch `ConfigError`, print `sebastian-telegram: <exc>` to stderr,
  and `raise SystemExit(1)`.
- Make the fake `pi` executable (`tests/bin/fake_pi.py`) executable or invoke
  via a tiny wrapper; tests can point `SEBASTIAN_TELEGRAM_PI_BIN` at the script
  path with a shebang and executable bit, or at `sys.executable` with a helper
  script — pick one and keep it consistent. Reference uses the executable
  script.
- No production code should special-case tests: the fake Bot API is reached
  only through `SEBASTIAN_TELEGRAM_API_BASE_URL`; fake `pi` only through
  `SEBASTIAN_TELEGRAM_PI_BIN` and inherited env.

## Verify

### Automated

`pytest tests/test_startup.py tests/test_service_restart.py` green. The restart
test takes ~5+ seconds because of the restart delay; keep it marked as a normal
test (it is the contract proof).

### Manual observation

Run the restart test with `-s` and print/inspect the temp log (temporarily, or
copy the log path into a persistent temp dir): confirm lines look like
`ts=... level=info event=turn_start chat=7 update=... session=tg-7`, the fake
`pi`'s recorded argv/env show no token, and the token `123:abc` never appears.

## If you get stuck

- Restart test times out waiting for an answer: you likely added the message
  before the fresh bridge finished its first-start backlog drain (wait for two
  `getUpdates` calls), or the state path is not shared between process 1 and
  process 2 (then process 2 treats it as first start and discards the new
  message).
- Process can't find the fake `pi`: check executable bit / shebang, or wrap
  with `sys.executable`. Also ensure `cwd`/vault exists.
- The HTTP server thread hangs shutdown: use `server.shutdown()` +
  `server.server_close()` in cleanup.
- Port env not picked up: check `SEBASTIAN_TELEGRAM_API_BASE_URL` is passed and
  `BotApiClient` strips trailing slash.
- Log shows a token: pass through `scrub` and check you didn't log the env or
  config repr.

## Reference

`d21452e` — `tests/test_service_restart.py`, `tests/test_startup.py`,
`tests/unitfile.py` (in L13). `b46af86` — `serve()`/`cli()` seam and startup
validation tests.
