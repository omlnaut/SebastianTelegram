# L4 — Bridge core & composition root

**Depth:** D (ports/adapters, wiring, filtering, failure containment)
**Reference:** `fe8708f` (#2) — `bridge.py`, `main.py`; tests
`tests/test_bridge.py`, `tests/fakes.py`

## Why this step

Now wire one vertical slice end to end: poll Telegram, ignore unknown chats,
run one `pi` turn for an allowlisted message, reply with the final text, and
advance the offset. Everything after this lesson fixes a weakness of this
simple version.

The bridge core owns **no I/O**. Telegram and `pi` arrive as injected ports, so
every behaviour is observable and deterministic in tests. This lesson
introduces the composition root that both production and tests use.

## Concepts in depth

### Ports and the composition root

Two ports — the small `Protocol` interfaces the core depends on:

```python
class Telegram(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]: ...
    async def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None: ...

class Pi(Protocol):
    async def start(self, session_id: str, prompt: str) -> TurnHandle: ...
```

Why ports at all? The alternative is the bridge importing `httpx` and
`asyncio.subprocess` directly. Then tests need real network and real `pi`
processes, concurrency races are timing-dependent, and the core's rules
(allowlist, filtering, answer choice) are entangled with I/O. With ports:

- `BotApiClient` and `SubprocessPi` are **adapters**; `Bridge` is the core.
- Tests inject `FakeTelegram` and `FakePi` and can hold a turn open with an
  event instead of sleeping.
- `Protocol` is structural: fakes do not inherit anything, they just match the
  method shapes. Dataclasses give value equality for assertions.

`build_service(config, logger, *, telegram=None, pi=None)` in `main.py` is the
**single composition path**: real adapters by default, fakes in tests. `serve(env)` loads config, configures logging, builds and runs;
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
- Session id for now: `tg-<chat_id>` (session persistence and generations
  come in L9).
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
- `turn_done`: chat, update, session, chars.
- `poll_failed`: scrubbed error.

### Async task hygiene

`Bridge.run()` runs until cancelled. Any spawned tasks must be cancelled and
awaited in a `finally` block so tests and systemd shutdown don't leak tasks.
In this lesson handling is sequential; L8 changes that to dispatch tasks.

## Write these failing tests first

### Create the importable skeleton and fakes first

Add the new model/config field, the bridge shell, and the composition helper
before writing the tests. Keep method bodies dummy (`raise NotImplementedError`)
and constructors only storing/accepting arguments.

`src/sebastian_telegram/telegram.py`: add `from_bot: bool` to `Update` (tests
pass it by keyword; reference field order is `update_id, chat_id, message_id,
from_bot, text`). `_to_update` remains the mapping function you extend.

`src/sebastian_telegram/config.py`: add `allowlist: frozenset[int]` to `Config`
and keep `load_config` constructible with placeholder values until you
implement parsing.

`src/sebastian_telegram/bridge.py`:

```python
class Bridge:
    def __init__(
        self,
        config: Config,
        telegram: Telegram,
        pi: Pi,
        logger: logging.Logger,
    ) -> None:
        ...  # accept/store arguments; no polling yet

    async def run(self) -> None:
        raise NotImplementedError

    async def handle_update(self, update: Update) -> None:
        raise NotImplementedError
```

The internal helpers (`_poll`, `_is_for_us`, `_run_turn`) are not imported by
tests; add them while implementing. `Bridge.run()` is the long-lived task the
test helper starts and cancels.

`src/sebastian_telegram/main.py`:

```python
def build_service(
    config: Config,
    logger: logging.Logger,
    *,
    telegram: Telegram | None = None,
    pi: Pi | None = None,
) -> Bridge:
    raise NotImplementedError

async def serve(env: Mapping[str, str] | None = None) -> None:
    ...  # existing L2 stub; wire through build_service when implementing
```

Create the test doubles in `tests/fakes.py` before the bridge tests (they are
test assets, not production stubs):

- `FakeTelegram` — records `sent` messages (each has `chat_id`, `text`,
  `reply_to`) and `offsets`; `queue_updates(batch)` queues poll responses;
  optional `fail_polls` raises `TelegramError` from `get_updates`, and optional
  `fail_sends` raises `TelegramError` from `send_message`; `get_updates`
  returns queued batches in order, otherwise yields to the event loop
  (`await asyncio.sleep(0)`) and returns `[]`. Later lessons extend the fake
  when they need documents, reactions or gates.
- `FakePi` — records `started` turns (each has `session_id`, `prompt`), returns
  handles whose `result()` yields a configurable `TurnResult`; default
  `TurnResult.success("ok")`. Later lessons add gates, hold/release, active
  tracking and failure injection.
- Helper `update(...)` building an `Update` with auto-incrementing ids.
- Helper to run the bridge for a scenario: start `bridge.run()` as a task, feed
  poll batches, wait until sent messages appear, then cancel and await it.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

In `tests/test_config.py` (unit/config tests calling `load_config(env=...)`):

- **Unit/config test** — `test_allowlist_parses_comma_separated_ints`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** valid env with `SEBASTIAN_TELEGRAM_ALLOWLIST="7, -100123 ,42"`.
  - **Assert:** `config.allowlist == frozenset({7, -100123, 42})`.
- **Unit/config test** — `test_missing_or_empty_allowlist_fails_loudly`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** parameterise missing key, `""`, and `"  "`.
  - **Assert:** each raises `ConfigError`.
- **Unit/config test** — `test_allowlist_rejects_empty_entries_and_non_integers`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** parameterise `"42,,43"` and `"42,nope"`.
  - **Assert:** each raises `ConfigError`.

In `tests/test_telegram_adapter.py` (unit/mapping test of `_to_update`):

- **Unit/mapping test (no HTTP)** —
  `test_update_model_maps_from_bot_with_default_false`.
  - **Call under test:** `_to_update(raw)`.
  - **Setup:** a recorded raw payload from a bot sender
    (`raw["message"]["from"]["is_bot"] == True`) and one with no
    `message.from`.
  - **Assert:** `from_bot` is `True`/`False` respectively, the default is
    `False`, and neither call crashes.

In `tests/test_bridge.py` (bridge integration tests: real `Bridge` + in-memory
`FakeTelegram`/`FakePi`, no HTTP/subprocess):

- **Bridge integration test** —
  `test_allowlisted_message_is_answered_plainly_as_a_reply`.
  - **Call under test:** run `Bridge.run()` with one queued update from
    allowlisted chat (`text="hello"`), then wait for the send and cancel.
  - **Setup:** `FakeTelegram` queued with the update; `FakePi` default
    `TurnResult.success("ok")`; config allowlist contains chat 7.
  - **Assert:** `FakePi.started[0]` has `session_id="tg-7"` and
    `prompt="hello"`; `FakeTelegram.sent[0]` has `chat_id=7`, `text="ok"`,
    `reply_to=<message_id>`.
- **Bridge integration test** —
  `test_message_from_a_chat_off_the_allowlist_is_ignored`.
  - **Call under test:** run `Bridge.run()` with an update from a chat not in
    the allowlist.
  - **Setup:** allowlist only chat 7; update from chat 99.
  - **Assert:** no `FakePi` starts, no `FakeTelegram` sends, and no log line
    contains the message text.
- **Bridge integration test** —
  `test_non_text_empty_and_bot_messages_are_ignored_without_crashing`.
  - **Call under test:** run `Bridge.run()` for each parameterised update.
  - **Setup:** allowlisted chat; parameterise `text=None`, `text="   "`,
    `from_bot=True`, `chat_id=None`.
  - **Assert:** no send and no pi start; the loop keeps polling without crashing.
- **Bridge integration test** — `test_two_messages_in_one_chat_continue_one_session`.
  - **Call under test:** run `Bridge.run()` with two updates for the same
    allowlisted chat.
  - **Setup:** both updates in queued batches, sequential handling.
  - **Assert:** both `FakePi.started` entries use `session_id="tg-7"`.
- **Bridge integration test** —
  `test_a_failed_turn_posts_a_notice_and_the_next_message_still_runs`.
  - **Call under test:** run `Bridge.run()` with two messages.
  - **Setup:** `FakePi` first returns
    `TurnResult("partial", "error", False, 1, "boom")`, second succeeds.
  - **Assert:** a failure notice is sent for the first update and does not
    contain `"partial"`; the second message is still answered.
- **Bridge integration/logging test** —
  `test_a_terminal_poll_failure_is_logged_and_the_loop_keeps_polling`.
  - **Call under test:** run `Bridge.run()`; `FakeTelegram.fail_polls` raises
    `TelegramError` once, then a later update arrives.
  - **Setup:** caplog/list logger capturing structured log events.
  - **Assert:** one `poll_failed` line is logged and the later update is
    handled.
- **Bridge integration test** —
  `test_transport_failure_between_turns_does_not_wedge_the_chat`.
  - **Call under test:** run `Bridge.run()`; `FakeTelegram.fail_sends` raises
    on one send, then a later update is queued.
  - **Setup:** failing send followed by a successful message.
  - **Assert:** the send failure is logged and later updates still poll and get
    handled.
- **Adapter contract test (no bridge)** — `test_the_answer_carries_no_parse_mode`.
  - **Call under test:** `BotApiClient.send_message(...)` through
    `MockTransport`.
  - **Setup:** L1's recording handler returning `{"ok": True, "result": ...}`.
  - **Assert:** request JSON has no `parse_mode` (this is already the L1
    adapter assertion; the bridge test just checks it calls `send_message`).
- **Bridge integration test (documents current weakness)** —
  `test_first_start_answers_a_pre_existing_update_for_now`.
  - **Call under test:** run `Bridge.run()` starting with an in-memory
    `offset=None` and a queued backlog update.
  - **Setup:** `FakeTelegram` queued with one update before the bridge polls.
  - **Assert:** for now the update is answered (you flip this expectation in
    L7 when you add backlog discard).

Run `pytest`; the tests collect and fail inside their bodies because the bridge
behaviour and loop are not implemented yet.

## Build it

- `telegram.py`: extend `Update` with `from_bot: bool`; map
  `message.from.is_bot` in `_to_update`, defaulting to `False` when `from` is
  missing or malformed.
- `bridge.py`:
  - `Bridge(config, telegram, pi, logger)`.
  - `run()` long-poll loop with an in-memory `offset`; `_poll` catches
    `TelegramError`, logs `poll_failed`, returns `None` and the loop continues.
  - `handle_update(update)` with `_is_for_us` and the simple turn flow.
  - `_run_turn(update, prompt)`; start, await result, handle failure, send
    text.
- `config.py`: add allowlist parsing/validation and `frozenset[int]` field.
- `main.py`:
  - `build_service(config, logger, *, telegram=None, pi=None)`.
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

`fe8708f` — `src/sebastian_telegram/{bridge,main}.py`,
`tests/test_bridge.py`, `tests/fakes.py`. (The reference file also contains
later lessons' fields; this lesson implements the subset above.)
