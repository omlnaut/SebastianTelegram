# L4 — Bridge core & composition root

**Depth:** B on ports/wiring, D on the Telegram/`pi` boundaries
**Reference:** `fe8708f` (#2) — `bridge.py`, `main.py`, `clock.py`; tests
`tests/test_bridge.py`, `tests/fakes.py`

## Why this step

Now wire one vertical slice end to end: poll Telegram, ignore unknown chats,
run one `pi` turn for an allowlisted message, reply with the final text,
advance the offset. Everything after this lesson fixes a weakness of this
simple version.

The bridge core owns **no I/O**. Telegram, `pi` and the clock arrive as injected
ports, so every behaviour is observable and deterministic in tests.

## Concepts

### Ports and the composition root

Three ports:

```python
class Telegram(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]: ...
    async def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None: ...
    async def send_document(self, ...) -> None: ...
    async def set_reaction(self, ...) -> None: ...

class Pi(Protocol):
    async def start(self, session_id: str, prompt: str) -> TurnHandle: ...

class Clock(Protocol):
    def now(self) -> float: ...        # wall clock: filenames, timestamps
    def monotonic(self) -> float: ...  # durations that must not jump
```

`build_service(config, logger, *, telegram=None, pi=None, clock=None)` is the
single composition path: real adapters by default, fakes in tests. `serve(env)`
loads config, configures logging, builds and runs; `cli()` wraps `serve()` and
turns `ConfigError` into stderr + exit 1. The real-process test in L12 and the
systemd unit both go through `cli()`, so it must stay the only wiring.

### Update filtering

Ignore silently when:

- `chat_id` is missing, or not in the allowlist,
- the sender is a bot (`from_bot`),
- `text` is missing or whitespace-only.

### The poll loop (simple version)

```text
frontier = persisted offset (or None)
if frontier is None:
    drain and discard backlog with timeout=0; set frontier to max update_id + 1
loop:
    updates = get_updates(offset, poll_timeout)
    if adapter failed terminally: log event=poll_failed and continue
    advance offset past the whole batch before doing work
    for each update: handle synchronously
```

- **First start discards the backlog.** Telegram keeps undelivered updates for
  ~24 h. On install, an old message must not trigger a `pi` run. A zero-timeout
  drain until an empty batch gives the starting offset.
- **Failures while discarding** are retried by polling again (adapter retries
  first; see L6). A failed poll is not fatal.
- **Offset advances before handling** so Telegram doesn't re-deliver work
  already in memory. (L7 makes this durable and handles failure correctly.)
- Handle an update: run the turn, await the result, deliver the answer. A
  failed turn posts a notice (later lessons refine wording) and the next
  message still runs; one bad update must not stop the service.
- Session id for now: `tg-<chat_id>` (persistence comes in L7).
- Answer text: plain `send_message` with `reply_to=update.message_id`, no
  `parse_mode`.

### Structured events

At minimum log `poll_failed`, `turn_start` (chat, update, session),
`turn_spawn_failed`, `turn_failed`, `turn_done` as `key=value` lines, with
errors passed through `scrub_exception`. Never log message or prompt text.

### Async task hygiene

`Bridge.run()` runs until cancelled. Any spawned tasks must be cancelled and
awaited in a `finally` block. In this lesson handling is sequential inside the
loop; L8 changes that to dispatch tasks.

## Write these failing tests first

Create fakes in `tests/fakes.py`:

- `FakeTelegram` — records `sent` messages, `documents`, `reactions`, and
  `offsets`; has a queue of poll responses (`queue_updates`); optional
  `fail_polls` and `fail_sends` lists; `send_message` sets a `send_started`
  event; later gains `send_gate` for holding a send open. `get_updates`
  returns queued batches in order, otherwise yields to the event loop and
  returns `[]`.
- `FakePi` — records `started` turns (session_id, prompt), returns handles;
  optional gate to hold turns open; tracks active/max-active per session;
  `hold/release/release_all/wait_for_starts` helpers for later lessons; a
  `fail_next` list for spawn errors; default result
  `TurnResult.success("ok")`.
- `FakeClock` — fixed `wall` and `mono` values.
- Helper `update(...)` building an `Update` with auto-incrementing ids.

Helper to run the bridge for a short scenario: start `bridge.run()` as a task,
feed poll batches, wait until sent messages appear, then cancel and await it.
(Reference uses a `run_bridge` context/helper.)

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
- `test_two_messages_in_one_chat_continue_one_session` — two updates →
  both started with `tg-7`.
- `test_a_failed_turn_posts_a_notice_and_the_next_message_still_runs` — first
  result `TurnResult("partial", "error", False, 1, "boom")`; notice is sent,
  does not contain `"partial"`; second message still answered.
- `test_a_successful_turn_with_no_text_says_no_output` — result `text=""` →
  sent text `"(no output)"` (reference behaviour; can be added in L5 if you
  prefer).
- `test_the_answer_carries_no_parse_mode` — inspect the adapter test rather
  than the fake: plain text.
- `test_transport_failure_between_turns_does_not_wedge_the_chat` — a
  `send_message` failure is logged, the loop keeps polling.
- `test_a_terminal_poll_failure_is_logged_and_the_loop_keeps_polling` —
  `FakeTelegram.fail_polls` raises `TelegramError` once; a `poll_failed` line
  is logged and a later update is handled.
- `test_a_failed_poll_while_discarding_the_backlog_still_discards_it` — the
  first poll raises, the drain retries, then discards and serves new messages.
- `test_first_start_discards_the_pending_backlog` — no persisted state yet;
  pre-existing update is not answered; a later message is.

## Build it

- `clock.py`: `Clock` Protocol, `SystemClock` (`time.time` / `time.monotonic`).
- `bridge.py`:
  - `Bridge(config, telegram, pi, clock, state, logger)`; `run()` and
    `handle_update(update)`.
  - `_is_for_us(update)`.
  - `_poll` catching `TelegramError` and logging `poll_failed`.
  - `_discard_backlog()`.
  - `_run_turn(update, prompt)`; simple version: start, await result, handle
    failure, send text.
- `state.py` (minimal for now): a `StateStore` with `offset()` returning `None`
  and in-memory get/set, or simply pass `state` with those methods. L7 makes it
  durable.
- `main.py`: `build_service`, `serve`, `cli`; `cli` catches `ConfigError`, exit
  1.

Do not add the queue, commands, documents or persistence yet.

## Verify

### Automated

`pytest tests/test_bridge.py` green. Tests never touch the real Telegram API or
spawn a real `pi`.

### Live check

Create `~/vault` (if absent), point `SEBASTIAN_TELEGRAM_PI_BIN` at your real
`pi`, set your chat ID in the allowlist, token file `600`, and a temporary
state path.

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
persisted yet, you may see the old update re-answered — note it as the problem
L7 fixes.

## If you get stuck

- Poll loop spins hot in tests: `FakeTelegram.get_updates` should `await
  asyncio.sleep(0)` when its queue is empty.
- `cli()` exits with a stack trace: catch `ConfigError` at the boundary and
  return exit 1.
- Logs include message content: check you didn't pass `update.text` as a log
  field; log only ids and lengths.
- Session id mismatch in assertion: reference uses `tg-{chat_id}`.

## Reference

`fe8708f` — `src/sebastian_telegram/{bridge,main,clock}.py`,
`tests/test_bridge.py`, `tests/fakes.py`.
