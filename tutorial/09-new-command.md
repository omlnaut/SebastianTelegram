# L9 — `/new` at its FIFO position

**Depth:** D (behavioural design / command semantics)
**Reference:** `8203865` (#9) — `bridge.py`, `scheduler.py`, `state.py`;
tests `tests/test_bridge.py` `/new` section

## Why this step

One session per chat is the settled policy; `/new` is the **only** reset (no
idle-based auto-reset — the vault carries durable state, and a magic reset
breaks "continue with that thing").

But `/new` must respect the queue: a `/new` sent **after** message A and
**before** message B must let A finish on the old session and make B start on
the fresh session. If `/new` were applied immediately, or if it were treated as
an out-of-band command that wipes the current session, A would run or finish in
an inconsistent place. So `/new` is not a command that resets right now — it is
a **control marker in the FIFO**.

## Concepts

### Command parsing

```python
parse_command(text) -> str | None
```

- Take the first whitespace-delimited token.
- Only if it starts with `/`, strip the leading `/`, take the part before any
  `@` (so `/new@mybot` works in groups), return it.
- Comparison is exact and lowercase against the bridge's commands.
- Any other slash command (`/help`, `/model …`), and all plain text, is
  forwarded to the agent verbatim as a prompt.
- If the text is not a command (including `None`/empty), return `None`.
- Commands with arguments: the token is all that is parsed in the reference;
  `/new` ignores trailing text.

`/status` and `/stop` will also route on this helper (L10/L11).

### The marker in the queue

L8's queue holds `QueueItem = QueuedMessage | QueuedNewSession`.

- `QueuedNewSession` has an `update` and a `done` future.
- `Bridge.handle_update` checks `parse_command`; for `"new"` it calls
  `scheduler.submit_new(update)`, which enqueues the marker and awaits its
  `done` future.
- The worker, when it pops a `QueuedNewSession`, awaits
  `scheduler.start_new_session(update)`, which for the bridge mints and persists
  the chat's next generation:
  `await self._start_new_session(update)`.
- The marker is not a message: when L11 adds the queue-depth counter it will
  count only `QueuedMessage`s, never markers.
- The marker does **not** interrupt the running turn. A `/new` sent during a
  turn waits; the running turn completes on the old session, then the marker
  mints the new session, then later messages run on it.
- A `/new` that is itself the first thing when idle is handled immediately by
  the worker (still in FIFO, just nothing ahead of it).
- `/new` sends no confirmation message in the reference. (If you add one, keep
  the tests clear; the settled behaviour is silence.)

### Session generations & persisted sessions

Until now the session id was always the deterministic `tg-<chat_id>`, so L7's
state file only needed `offset`. `/new` makes the chosen session non-default,
so this lesson extends the JSON file with a chat-to-session mapping:

```json
{
  "offset": 42,
  "sessions": {"7": "tg-7-1", "-100123": "tg--100123"}
}
```

- `session_for(chat_id)`: the persisted value or the default `tg-<chat_id>`
  (note the double dash for negative chat IDs: chat `-100123` → `tg--100123`).
- `remember_session(chat_id, session_id)`: stores the chosen id in state.
- JSON object keys are strings: convert chat ids back to `int` on load.

`sessions[chat_id]` in state is initially absent; `start_new_session(chat_id)`:

1. Compute current generation: for `tg-<chat_id>` → 0; for
   `tg-<chat_id>-<n>` → `n` if suffix is digits; anything else → 0.
2. `next = generation + 1`, session id `tg-<chat_id>-<next>`.
3. `remember_session(chat_id, session_id)` and persist.
4. Log `event=session_new` with chat, update and session.
5. Never reuse a generation: after a restart the persisted value determines
   the next number.

Before spawning a message's turn, `_run_turn` calls
`remember_session(chat_id, session_for(chat_id))` and persists, so the session
actually used is recorded even before the turn completes, which makes the
chosen session survive a restart.

Minting happens at the marker's queue position, not when the `/new` update
arrives, so arrival ordering and execution ordering agree.

### Why not out-of-band?

Out-of-band is for commands that control or observe the run (`/stop`,
`/status`) and must not wait behind it. `/new` is a state transition in the
chat's timeline; making it immediate would let messages sent before it run
after the reset, or require cancelling the running turn. The FIFO marker gives
the intuitive semantics for free.

Also note: the `/new` update's frontier advances when the marker is applied
(handled). Messages before it must have finished for the marker to be popped,
since one worker handles items in order.

## Write these failing tests first

Unit-level parser tests (same file as bridge tests or `test_bridge.py`):

- `test_parse_command_extracts_lowercase_name` — `"/new"` → `"new"`,
  `"/new@seb_bot"` → `"new"`, `"/NEW"` → `"NEW"` (not matched by bridge,
  forwarded).
- `test_parse_command_returns_none_for_plain_text` — `"hello"`,
  `" /new"`? (`split` handles leading whitespace — decide and test;
  reference splits on whitespace so `" /new"` → `"new"`), `None`/empty.
- `test_unknown_slash_commands_are_forwarded_verbatim` — `/help something`
  starts a `pi` turn with the exact text.

Bridge tests:

- `test_new_while_idle_switches_the_next_message_to_a_fresh_session` — send
  `/new`, then a message; the message starts with `tg-7-1`; no answer posted
  for `/new`.
- `test_new_is_a_fifo_marker_between_two_messages` — send message A, `/new`,
  message B in one batch (or with A held): A starts on `tg-7`, then `/new`
  applies, then B starts on `tg-7-1`; order of pi starts/prompts is A then B
  and sessions are old then new.
- `test_new_does_not_interrupt_a_running_turn` — hold A, send `/new` and B;
  release A; A's session remains `tg-7` and A is answered; B uses `tg-7-1`.
- (The "`/new` is not counted in queue depth" test belongs in L11 once
  `/status` and the queue-depth counter exist.)
- `test_new_generation_survives_a_restart` — `/new` → `tg-7-1`; new bridge with
  same state path; next `/new` → `tg-7-2`, never back to `tg-7-1`.
- `test_a_persisted_session_is_used_after_a_restart` — pre-write state with
  `sessions={"7": "tg-7-custom"}`; next message uses `tg-7-custom`. (The state
  file stores a string; generation parsing only decides the next `/new`.)
- `test_new_command_works_with_a_botname_suffix` — `/new@mybot` behaves like
  `/new`.
- `test_a_failed_new_application_leaves_the_update_unhandled` — optional: if
  minting raises, `submit_new` re-raises and frontier stays behind.
- `test_messages_after_failed_turn_before_new_use_old_session` — optional
  ordering check if you want to pin failure+marker interaction.

State tests (session mapping and generation minting arrive here with `/new`):

- `test_state_round_trips_offset_and_sessions` — save then reload in a new
  `StateStore` gives the same int-keyed sessions and offset.
- `test_session_id_defaults_to_the_chat_id_and_keeps_the_sign` — chat `-7`
  default is `tg--7`.
- `test_a_persisted_session_wins_over_the_default`.
- `test_start_new_session_increments_and_never_reuses` — base `tg-7` →
  `tg-7-1` → `tg-7-2`; reload the same state file and the next is `-3`.
- `test_generation_parsing_edge_cases` — persisted `tg-7-2` → `-3`; a
  persisted value not matching `tg-<chat>-<digits>` (e.g. `custom-id`)
  restarts at `-1` (document your chosen rule and test it).
- `test_session_generation_persists_immediately_on_new`.

## Build it

- `bridge.py`:
  - `parse_command(text)` module function (keep lowercase exact matching at call
    sites; helper returns the name as written).
  - In `handle_update`: after `_is_for_us`, compute `command`; for `"new"` call
    `await self._scheduler.submit_new(update)` and return.
  - `_start_new_session(update)`: `self._state.start_new_session(chat_id)`;
    `self._state.persist()`; log `session_new`.
  - In `_run_turn`, before spawning: `remember_session(chat_id,
    session_for(chat_id))` and `persist()`.
  - Pass `self._start_new_session` as the scheduler's `start_new_session`
    callback (and keep passing `self._run_turn`).
- `scheduler.py`:
  - `QueuedNewSession` dataclass with `update` and `done` future.
  - `QueueItem = QueuedMessage | QueuedNewSession` as the worker's queue item
    type. (Queue-depth counting is added in L11; it will count messages only.)
  - `_ChatWorker._handle` branches on `QueuedNewSession` and calls
    `scheduler.start_new_session(item.update)`; failures propagate into
    `item.done` through the worker's existing try/except/finally.
  - `Scheduler.submit_new(update)` mirrors `submit` without reactions.
  - Add a `start_new_session` callback to `Scheduler` (implemented by `Bridge`).
- `state.py`:
  - Extend `State` with `sessions: dict[int, str]` and serialize it alongside
    `offset` in the same atomic JSON file; parse keys back to `int` on load.
  - Add `session_for(chat_id)`, `remember_session(chat_id, session_id)`, and
    `start_new_session(chat_id)` using `_generation`.

Do not give `/new` a reply message; keep the frontier semantics from L7.

## Verify

### Automated

`pytest` green, especially ordering tests with held turns.

### Live check (real Telegram + real `pi`)

Run the service. Send "remember the word ALPHA and reply ok". Wait for the
answer. Send `/new`. Send "what word did I ask you to remember?" — the chat
session is now `tg-<chat>-1` (logs show `event=session_new` then
`session=tg-...-1`), so the agent has no transcript memory of the earlier turn
(only whatever lives in the vault). Send another message to confirm the new
session continues.

Then test ordering: send a slow request ("sleep 10 then say done") and
immediately `/new` and "say beta". Confirm the slow turn's answer arrives, and
the next turn starts on the new generation (logs: old session for the slow
turn, then `session_new`, then new session for beta).

Check `state.json` has `"sessions": {"<chat>": "tg-<chat>-1"}` and restart the
service; another message still uses `tg-<chat>-1`, and a second `/new` gives
`-2`.

## If you get stuck

- `/new` does something immediate: check `handle_update` dispatches it to
  `submit_new`, not to `start_new_session` directly.
- When L11 adds queue depth, make sure it counts `QueuedMessage` items only,
  never `QueuedNewSession` markers.
- Session id doubles a dash for negative chat IDs (`tg--100123-1`): that's
  expected from `f"tg-{chat_id}"` and `_generation`'s prefix.
- Test ordering flake: use `FakePi.hold()`/gates rather than timing sleeps.

## Reference

`8203865` — `src/sebastian_telegram/{bridge,scheduler,state}.py`,
`tests/test_bridge.py` (`/new` tests), `README.md` `/new` section.
