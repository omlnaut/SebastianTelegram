# L4 — Bridge core & composition root

**Depth:** D (ports/adapters, wiring, filtering, failure containment)
**Reference:** `fe8708f` (#2) — `bridge.py`, `main.py`, `clock.py`; tests
`tests/test_bridge.py`, `tests/fakes.py`

## Why this step

Now wire one vertical slice end to end: poll Telegram, ignore unknown chats,
run one `pi` turn for an allowlisted message, reply with the final text, and
advance the offset. Everything after this lesson fixes a weakness of this
simple version.

The bridge core owns **no I/O**. Telegram, `pi` and the clock arrive as injected
ports, so every behaviour is observable and deterministic in tests. This lesson
introduces the composition root that both production and tests use.

## Concepts in depth

### Ports and the composition root

Three ports — the small `Protocol` interfaces the core depends on:

```python
class Telegram(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]: ...
    async def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None: ...

class Pi(Protocol):
    async def start(self, session_id: str, prompt: str) -> TurnHandle: ...

class Clock(Protocol):
    def now(self) -> float: ...        # wall clock: filenames, timestamps
    def monotonic(self) -> float: ...  # durations that must not jump
```

Why ports at all? The alternative is the bridge importing `httpx` and
`asyncio.subprocess` directly. Then tests need real network and real `pi`
processes, concurrency races are timing-dependent, and the core's rules
(allowlist, filtering, answer choice) are entangled with I/O. With ports:

- `BotApiClient`, `SubprocessPi`, `SystemClock` are **adapters**; `Bridge` is
  the core.
- Tests inject `FakeTelegram`, `FakePi`, `FakeClock` and can hold a turn open
  with an event instead of sleeping.
- `Protocol` is structural: fakes do not inherit anything, they just match the
  method shapes. Dataclasses give value equality for assertions.

`Clock` is split into `now()` (wall time, for filenames/timestamps) and
`monotonic()` (durations that must not jump when NTP adjusts the clock).
`SystemClock` delegates to `time.time()` / `time.monotonic()`.

`build_service(config, logger, *, telegram=None, pi=None, clock=None)` in
`main.py` is the **single composition path**: real adapters by default, fakes
in tests. `serve(env)` loads config, configures logging, builds and runs;
`cli()` wraps `serve()` and turns `ConfigError` into stderr + exit 1. The
real-process test in L12 and the systemd unit both go through `cli()`, so this
must stay the only wiring. (L7 will add the state store inside
`build_service`.)

### Update filtering

Filtering needs one piece of information the L1 port model did not carry: who
sent the message. Extend `Update` with `from_bot: bool` now, mapped from
`raw["message"]["from"]["is_bot"]` and defaulting to `False` when
`raw["message"]` has no `from` (some message types omit it). In L1 nothing
acted on the sender, so the field was left out; now the rule below needs it.

Ignore silently when:

- `chat_id` is missing, or not in the allowlist;
- the sender is a bot (`from_bot`), preventing bot-to-bot loops;
- `text` is missing or whitespace-only (photos, stickers, empty edits).

"Silently" means no turn, no reply, no log of message text. Filtering happens
before any command parsing or scheduling, so a stranger cannot use `/status`
or `/stop` either.

### Allowlist configuration

The allowlist is part of the startup contract:

- `SEBASTIAN_TELEGRAM_ALLOWLIST` is required (no allowlist means "answer
  everyone", which is the wrong default for a bot attached to an agent with
  vault access).
- Comma-separated integer chat IDs; trim whitespace; no empty entries; a
  non-integer entry is a `ConfigError`.
- Parsed to a `frozenset[int]` (membership checks, immutable, hashable).
- Extend `Config` and `tests/test_config.py` for this field now.

### The poll loop (simple version)

```text
offset = None
loop:
    updates = get_updates(offset, poll_timeout)
    if the adapter failed terminally: log event=poll_failed and continue
    advance offset past the whole batch before doing work
    for each update: handle synchronously
```

- **First-start backlog:** with `offset = None`, Telegram returns unconfirmed
  updates, including messages from before the bridge was installed. This
  simple version answers them, which is wrong — L7 adds the zero-timeout
  backlog drain when it introduces persisted state. Note the problem during
  your live check; don't fix it yet.
- **Offset advances before handling** so Telegram doesn't re-deliver updates
  already in memory while they are being processed. This is also in-memory
  only for now; L7 makes it durable and failure-safe.
- Handle an update: run the turn, await the result, deliver the answer. A
  failed turn posts a notice and the next message still runs; one bad update
  must not stop the service.
- Session id for now: `tg-<chat_id>` (persistence and generations come in L7
  and L9).
- Answer text: plain `send_message` with `reply_to=update.message_id`, no
  `parse_mode`.

### Sequential handling and its limits

This lesson handles updates one at a time inside the loop. That is correct for
one chat and one message, but it has two problems that L8 fixes:

1. A slow turn blocks polling, so a message in another chat waits for it.
2. If you naively spawned a task per message without per-chat ordering, two
   messages in one chat could run `pi` concurrently on the same session id —
   which `pi` does not lock and which forks the session transcript.

Leave both problems in place for now. The next lessons teach why they exist.

### Structured events

At minimum log `poll_failed`, `turn_start` (chat, update, session),
`turn_spawn_failed`, `turn_failed`, `turn_done` as `key=value` lines, with
errors passed through `scrub_exception`. Never log message or prompt text.

- `turn_start`: chat, update, session.
- `turn_spawn_failed`: chat, update, session, scrubbed error.
- `turn_failed`: chat, update, session, exit, stop, scrubbed stderr tail.
- `turn_done`: chat, update, session, chars, truncated (fields arrive/refine
  in L5).
- `poll_failed`: scrubbed error.

### Async task hygiene

`Bridge.run()` runs until cancelled. Any spawned tasks must be cancelled and
awaited in a `finally` block so tests and systemd shutdown don't leak tasks.
In this lesson handling is sequential; L8 changes that to dispatch tasks.

## Write these failing tests first

First extend `tests/test_config.py`:

- `test_allowlist_parses_comma_separated_ints` — `"7, -100123 ,42"` →
  `frozenset({7, -100123, 42})`.
- `test_missing_or_empty_allowlist_fails_loudly` — missing, `""`, `"  "`.
- `test_allowlist_rejects_empty_entries_and_non_integers` — `"42,,43"`,
  `"42,nope"`.

In `tests/test_telegram_adapter.py`, extend the adapter coverage:

- `test_update_model_maps_from_bot_with_default_false` — record a real
  bot-sender payload and a payload without `message.from`; `_to_update` maps
  `raw["message"]["from"]["is_bot"]` to `from_bot`, defaulting to `False` and
  never crashing.

In `tests/test_bridge.py`, create fakes in `tests/fakes.py`:

- `FakeTelegram` — records `sent` messages (chat_id, text, reply_to),
  documents, reactions and `offsets`; has a queue of poll responses
  (`queue_updates`); optional `fail_polls` to raise `TelegramError`;
  `get_updates` returns queued batches in order, otherwise yields to the event
  loop (`await asyncio.sleep(0)`) and returns `[]`. Later lessons add gates.
- `FakePi` — records `started` turns (session_id, prompt), returns handles with
  a configurable `TurnResult`; default `TurnResult.success("ok")`. Later
  lessons add gates, hold/release, active tracking and failure injection.
- `FakeClock` — fixed `wall` and `mono` values.
- Helper `update(...)` building an `Update` with auto-incrementing ids.
- Helper to run the bridge for a scenario: start `bridge.run()` as a task, feed
  poll batches, wait until sent messages appear, then cancel and await it.

Tests:

- `test_allowlisted_message_is_answered_plainly_as_a_reply` — one update from
  allowlisted chat with `text="hello"`; `FakePi.started` has
  `session_id="tg-7"`, `prompt="hello"`; `FakeTelegram.sent[0]` has
  `chat_id=7`, `text="ok"`, `reply_to=<message_id>`.
- `test_message_from_a_chat_off_the_allowlist_is_ignored` — no pi start, no
  send, no log of message text.
- `test_non_text_empty_and_bot_messages_are_ignored_without_crashing` —
  parameterise `text=None`, `text="   "`, `from_bot=True`, `chat_id=None`; no
  send/start.
- `test_two_messages_in_one_chat_continue_one_session` — two updates on the
  same allowlisted chat both start with `tg-7`.
- `test_a_failed_turn_posts_a_notice_and_the_next_message_still_runs` — first
  result `TurnResult("partial", "error", False, 1, "boom")`; notice is sent
  and does not contain `"partial"`; second message still answered.
- `test_a_terminal_poll_failure_is_logged_and_the_loop_keeps_polling` —
  `FakeTelegram.fail_polls` raises `TelegramError` once; a `poll_failed` line
  is logged and a later update is handled.
- `test_transport_failure_between_turns_does_not_wedge_the_chat` — a
  `send_message` failure is logged, and later updates still poll.
- `test_the_answer_carries_no_parse_mode` — verified in the adapter test from
  L1; the bridge just calls `send_message`.
- `test_first_start_answers_a_pre_existing_update_for_now` — documents the
  current weakness: with no offset, a queued backlog update is answered. In L7
  you flip this expectation as you add backlog discard. (Writing it now makes
  the L7 change visible.)

Run `pytest`; the bridge core tests fail because `bridge.py` and the loop do
not exist yet.

## Build it

- `clock.py`: `Clock` Protocol, `SystemClock`.
- `telegram.py`: extend `Update` with `from_bot: bool`; map
  `message.from.is_bot` in `_to_update`, defaulting to `False` when `from` is
  missing or malformed.
- `bridge.py`:
  - `Bridge(config, telegram, pi, clock, logger)`.
  - `run()` long-poll loop with an in-memory `offset`; `_poll` catches
    `TelegramError`, logs `poll_failed`, returns `None` and the loop continues.
  - `handle_update(update)` with `_is_for_us` and the simple turn flow.
  - `_run_turn(update, prompt)`; start, await result, handle failure, send
    text.
- `config.py`: add allowlist parsing/validation and `frozenset[int]` field.
- `main.py`:
  - `build_service(config, logger, *, telegram=None, pi=None, clock=None)`.
  - `serve(env)` loads config, configures logging, builds and runs the bridge.
  - `cli()` catches `ConfigError`, exit 1.
  - Remove the L1 echo loop.
- Do not add the queue, commands, documents or persistence yet.

## Verify

### Automated

`pytest tests/test_config.py tests/test_bridge.py` green. Tests never touch the
real Telegram API or spawn a real `pi`.

### Live check

Create `~/vault` (if absent), point `SEBASTIAN_TELEGRAM_PI_BIN` at your real
`pi`, set your chat ID in the allowlist, token file mode `600`; no state path
is needed yet.

```bash
SEBASTIAN_TELEGRAM_TOKEN_FILE=... SEBASTIAN_TELEGRAM_ALLOWLIST=<your-id> \
  SEBASTIAN_TELEGRAM_VAULT_DIR=~/vault \
  .venv/bin/sebastian-telegram
```

Send the bot "say hello and remember the number 41". Confirm you get the real
`pi` final answer as a reply. Send a second message "what number did I mention?"
and see the session continue. Watch stderr: `event=turn_start`, `event=turn_done`,
`key=value` lines, no token, no message text.

Then Ctrl-C and restart: send another message. Because the offset is not
persisted yet, you may see old updates re-answered. Also send a message from a
chat ID not on the allowlist (or just note Telegram's backlog behavior) and
confirm it is ignored. These are the problems L7 fixes.

## If you get stuck

- Poll loop spins hot in tests: `FakeTelegram.get_updates` should `await
  asyncio.sleep(0)` when its queue is empty.
- `cli()` exits with a stack trace: catch `ConfigError` at the boundary and
  return exit 1.
- Logs include message content: check you didn't pass `update.text` as a log
  field; log only ids and lengths.
- Session id mismatch in assertion: reference uses `tg-{chat_id}` for now.
- Test hangs: cancel and await `bridge.run()` in a `finally`; don't leave the
  task running after the test.

## Reference

`fe8708f` — `src/sebastian_telegram/{bridge,main,clock}.py`,
`tests/test_bridge.py`, `tests/fakes.py`.
