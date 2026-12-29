# L11 — `/status` out of band

**Depth:** D (behavioural design / command semantics)
**Reference:** `d998c8f` (#8) — `bridge.py`, `scheduler.py`; tests
`tests/test_bridge.py` `/status` section

## Why this step

The human wants to know what the bridge is doing without waiting for a turn to
finish: is a turn running, for how long, how many messages are waiting, and
which session is in use? `/status` reports this in one short plain-text line,
answered **out of band** so it never queues behind the work it describes.

## Concepts

### Output format (exact)

One plain-text line, as a reply to the `/status` message:

- While a turn runs:
  `running for <n>s, <n> queued, session <session_id>`
- Otherwise:
  `idle, <n> queued, session <session_id>`

`<n>` for elapsed is an integer number of seconds, minimum 0. `<n> queued`
counts **messages** waiting behind the running turn, not `/new` control markers
and not the running turn itself.

Examples:

```text
running for 12s, 2 queued, session tg-7
idle, 0 queued, session tg-7-2
```

No newlines, no Markdown, no document. The reference test asserts `< 100`
chars and no `\n`.

### Where elapsed time comes from

`/status` is the first thing that needs durations. Extend L5's `Clock` port
with `monotonic() -> float` (`SystemClock` delegates to `time.monotonic()`).
Wall time from `now()` is for filenames; elapsed durations must not jump when
NTP adjusts the clock.

L8's empty `Turn` marker gains `started_at: float | None`. `Scheduler` now
takes the injected `clock`, and `begin_turn()` (called by the worker when it
starts the item, not when the update arrived) creates
`Turn(started_at=clock.monotonic())`.

Elapsed = `max(0, clock.monotonic() - started_at)`; `int()` truncates. Because
the clock is the injected port, tests advance a `FakeClock.mono` instead of
sleeping.

`session_id` comes from the state store (`session_for(chat_id)`), so it reflects
the current generation (`tg-7-2` after `/new`). `/status` does **not** mint or
modify sessions.

### Snapshot without waiting

`Scheduler.status(chat_id) -> ChatStatus`:

```python
@dataclass(frozen=True)
class ChatStatus:
    running: bool
    started_at: float | None
    queued: int
```

- Unknown chat / no worker → `ChatStatus(running=False, started_at=None,
  queued=0)`.
- Worker exists → `running = worker.turn is not None`; `started_at =
  worker.turn.started_at` if running else `None`; `queued =
  worker.waiting_messages`.
- Never awaits: `/status` reads attributes and replies immediately even while a
  long turn is running.
- Add `waiting_messages: int` to `_ChatWorker` in this lesson: increment it in
  `put` only for `QueuedMessage` (not `QueuedNewSession` markers) and
  decrement it when the worker pops a message from the queue — so it is
  exactly "messages waiting, not the one running".

The elapsed arithmetic is a pure helper in `bridge.py`, e.g.
`status_line(status, session_id, clock) -> str`, so it can be unit-tested
without a bridge.

### Command routing recap

```text
handle_update:
  filter (_is_for_us)
  command = parse_command(text)
  "stop"   -> handle_stop(update)      # out-of-band
  "status" -> handle_status(update)    # out-of-band
  "new"    -> scheduler.submit_new     # in-FIFO marker
  else     -> scheduler.submit(update) # forwarded to pi
```

- Works with `@botname` suffix via `parse_command`.
- Unknown slash commands and plain text still go to `pi`.
- Filtered chats (`_is_for_us` false) get nothing, including for `/status`.
- `/status` logs `event=status_requested` with chat, update, session, running,
  queued.

## Write these failing tests first

Extend `FakeClock` from L5 with a controllable `mono` value (e.g. default
`0.0`) returned by `monotonic()` so elapsed-time tests do not sleep.

Unit test for the pure line (optional but nice):

- `test_status_line_formats_idle_and_running` — idle with session `tg-7-2` →
  `idle, 0 queued, session tg-7-2`; running with `started_at=1000`,
  `clock.mono=1012` → `running for 12s, 2 queued, session tg-7`;
  clock before start → `running for 0s` (clamped).

Bridge tests:

- `test_status_while_idle_reports_idle_zero_queued_and_the_current_session` —
  seed state with session `tg-7-2`; `/status` → pi not started, sent
  `SentMessage(chat_id=7, text="idle, 0 queued, session tg-7-2",
  reply_to=9)`.
- `test_status_mid_run_reports_running_an_increasing_elapsed_time_and_the_queue`
  — hold turn 1, queue two messages; advance `FakeClock.mono` by 12, `/status`
  → `running for 12s, 2 queued, session tg-7`; advance by 30, `/status` →
  `running for 42s, 2 queued, session tg-7`; release and gather.
- `test_status_answers_immediately_even_while_a_long_turn_is_running` — hold
  turn 1; `/status` completes within 1 s while the running task is still not
  done; reply says `running for 0s, 0 queued, session tg-7`; after release the
  long answer follows.
- `test_status_after_the_turn_finishes_reports_idle_again` — run a quick turn,
  then `/status` → idle line.
- `test_status_is_one_line_of_plain_text` — no `\n`, short, no document.
- `test_status_is_not_forwarded_to_the_agent` — no pi start.
- `test_status_works_with_a_botname_suffix` — `/status@sebastian_telegram_bot`
  → idle line.
- `test_status_in_a_chat_off_the_allowlist_is_ignored_silently` — no send.
- `test_status_reports_only_its_own_chats_run_and_queue` — chat 7 running with
  one queued; `/status` from chat 8 → `idle, 0 queued, session tg-8`.
- `test_status_after_new_reports_the_new_session` — optional: `/new` then
  `/status` shows `tg-7-1`.
- `test_new_is_not_counted_as_a_queued_message` — while A runs, `/new` +
  message B: `/status` reports `1 queued`, not 2.
- `test_status_does_not_alter_the_queue_or_the_running_turn` — implicit in the
  above; hold and check turn still running and answers after release.

## Build it

- `clock.py`: add `monotonic()` to the `Clock` Protocol and `SystemClock`.
- `scheduler.py`:
  - `ChatStatus` dataclass (frozen).
  - `Scheduler.status(chat_id)` reading `_workers` without awaiting.
  - Add `_ChatWorker.waiting_messages`: incremented in `put` only for
    `QueuedMessage`, decremented when the worker pops a message.
  - `Turn` gains `started_at: float | None`; `Scheduler` takes the injected
    `clock`; `begin_turn()` returns `Turn(started_at=clock.monotonic())` and
    the worker uses it instead of constructing `Turn()` directly.
- `bridge.py`:
  - `status_line(status, session_id, clock)` helper.
  - In `handle_update`, route `"status"` to `_handle_status(update)` before the
    scheduler.
  - `_handle_status`: read `scheduler.status(chat_id)` and
    `state.session_for(chat_id)`; log `status_requested`; send the formatted
    line with `reply_to=update.message_id`. No parse_mode (port handles plain
    text).
  - Pass `clock` to `Scheduler` when constructing it.
- No new state fields, no async waiting on the worker.

## Verify

### Automated

`pytest tests/test_bridge.py` green, especially the elapsed clock tests which
must not sleep.

### Live check (real Telegram + real `pi`)

Start the service:

1. While idle, send `/status` → `idle, 0 queued, session tg-<chat>` as a reply.
2. Send a long request (e.g. bash sleep 20, then done), immediately send
   `/status`, then send another message and `/status` again:
   - the status reply lands immediately, while the turn is still running,
   - it reports `running for Ns, 1 queued, session ...`,
   - elapsed increases between the two replies.
3. After the turn finishes and the queued message finishes, `/status` says
   `idle, 0 queued, ...`.
4. Send `/new`, then `/status`: session id ends in `-1`.

## If you get stuck

- Elapsed always 0: you may be stamping `started_at` with `clock.now()` (wall)
  and subtracting `clock.monotonic()` (or vice versa). Both stamp and read must
  use `monotonic()`.
- Queue depth includes the running item: decrement when the worker pops the
  message, not when it finishes.
- `/status` waits behind a held turn: check it is routed in `handle_update`
  before `scheduler.submit`, not queued as a message.
- Status shows the old session after `/new`: read `state.session_for(chat_id)`,
  not a value cached in the bridge.

## Reference

`d998c8f` — `src/sebastian_telegram/{bridge,scheduler}.py`,
`tests/test_bridge.py` (`/status` tests), `README.md` `/status` section.
