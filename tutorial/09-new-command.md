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

### Create the importable skeleton and fakes first

Add the command parser, scheduler marker shape, and session-state methods
before writing the tests. Keep bodies dummy (`raise NotImplementedError`) and
constructors only accepting/storing arguments.

`src/sebastian_telegram/bridge.py`:

```python
def parse_command(text: str) -> str | None:
    raise NotImplementedError
```

`Bridge.handle_update` routes commands; its constructor signature does not
change. `_start_new_session(update)` is internal.

`src/sebastian_telegram/scheduler.py`:

```python
@dataclass
class QueuedNewSession:
    update: Update
    done: asyncio.Future[Exception | None]

QueueItem = QueuedMessage | QueuedNewSession

class Scheduler:
    def __init__(
        self,
        telegram: Telegram,
        logger: logging.Logger,
        run_message: Callable[[Update, str], Awaitable[None]],
        start_new_session: Callable[[Update], Awaitable[None]],
        *,
        secret: Secret | None = None,
    ) -> None:
        ...  # accept/store; no workers yet

    async def submit(self, update: Update) -> None:
        raise NotImplementedError

    async def submit_new(self, update: Update) -> None:
        raise NotImplementedError
```

`src/sebastian_telegram/state.py`: extend `State` and `StateStore`:

```python
@dataclass
class State:
    offset: int | None = None
    sessions: dict[int, str] = field(default_factory=dict)

class StateStore:
    # existing constructor/load/save/offset/set_offset/persist stay
    def session_for(self, chat_id: int) -> str:
        raise NotImplementedError
    def remember_session(self, chat_id: int, session_id: str) -> None:
        raise NotImplementedError
    def start_new_session(self, chat_id: int) -> str:
        raise NotImplementedError
```

`StateStore.start_new_session` mints/remembers in memory; the bridge persists
at the command's queue position. `_generation(session_id, chat_id)` is an
internal helper; tests exercise it through `start_new_session`/`session_for`.

No new test-double classes are needed: reuse `FakeTelegram`, `FakePi` and a real
`StateStore` on `tmp_path`; pre-write state JSON for persisted-session cases.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

Unit-level parser tests (in `tests/test_bridge.py`; pure function, no bridge):

- **Unit/parser test** — `test_parse_command_extracts_lowercase_name`.
  - **Call under test:** `parse_command(text)` directly.
  - **Setup:** strings `"/new"`, `"/new@seb_bot"`, `"/NEW"`.
  - **Assert:** `"/new" -> "new"`; `"/new@seb_bot" -> "new"`;
    `"/NEW" -> "NEW"` (bridge matching is exact/lowercase, so it is forwarded).
- **Unit/parser test** — `test_parse_command_returns_none_for_plain_text`.
  - **Call under test:** `parse_command(text)` directly.
  - **Setup:** `"hello"`, leading-whitespace `" /new"` (decide and pin your
    convention; reference splits whitespace so this gives `"new"`), `None` and
    empty text.
  - **Assert:** plain text/None/empty return `None`; pin the leading-whitespace
    result you choose.
- **Bridge integration test (command routing)** —
  `test_unknown_slash_commands_are_forwarded_verbatim`.
  - **Call under test:** `Bridge.run()` with one update whose text is
    `"/help something"`.
  - **Setup:** allowlisted chat; default `FakePi`.
  - **Assert:** starts one pi turn with the exact prompt `"/help something"`.

Bridge tests (bridge integration tests: real `Bridge`/`Scheduler`, real
`StateStore` on `tmp_path`, `FakeTelegram`/`FakePi`, no HTTP/subprocess):

- **Bridge integration test** —
  `test_new_while_idle_switches_the_next_message_to_a_fresh_session`.
  - **Call under test:** `Bridge.run()` receiving `/new`, then a message.
  - **Setup:** state path fresh; two queued updates.
  - **Assert:** message starts a pi turn with `session_id="tg-7-1"`; no answer
    is posted for `/new`.
- **Bridge integration test** — `test_new_is_a_fifo_marker_between_two_messages`.
  - **Call under test:** `Bridge.run()` with message A, `/new`, message B in
    one batch (or A held).
  - **Setup:** `FakePi` records starts/prompts; state path fresh.
  - **Assert:** starts are A then B; session ids are `tg-7` then `tg-7-1`;
    `/new` posts no message.
- **Bridge integration test** — `test_new_does_not_interrupt_a_running_turn`.
  - **Call under test:** `Bridge.run()` with A held, then `/new` and B queued.
  - **Setup:** `FakePi.hold()` holds A; release after queueing `/new`/B.
  - **Assert:** A remains on `tg-7` and is answered; B starts on `tg-7-1`.
- (The "`/new` is not counted in queue depth" test belongs in L11 once
  `/status` and the queue-depth counter exist.)
- **Bridge integration/restart test** —
  `test_new_generation_survives_a_restart`.
  - **Call under test:** run `Bridge.run()` with `/new`; construct/run a new
    `Bridge` against the same state path; send another `/new`.
  - **Setup:** persisted session from first `/new`; new `StateStore`/bridge.
  - **Assert:** first session is `tg-7-1`; next `/new` mints `tg-7-2` and never
    reuses `tg-7-1`.
- **Bridge integration/restart test** —
  `test_a_persisted_session_is_used_after_a_restart`.
  - **Call under test:** `Bridge.run()` with one message after loading state.
  - **Setup:** pre-write state JSON with `"sessions": {"7": "tg-7-custom"}`.
  - **Assert:** next message starts with `session_id="tg-7-custom"`.
- **Bridge integration test** — `test_new_command_works_with_a_botname_suffix`.
  - **Call under test:** `Bridge.run()` with `/new@mybot` then a message.
  - **Setup:** fresh state; two updates.
  - **Assert:** behaves like `/new`; next message uses `tg-7-1` and `/new@mybot`
    is not sent to pi.
- **Bridge integration failure test** —
  `test_a_failed_new_application_leaves_the_update_unhandled` (optional).
  - **Call under test:** `Bridge.run()` with `/new`, where session minting
    raises (e.g. injected failing `StateStore.start_new_session`).
  - **Setup:** state path/state double configured to raise; capture logs.
  - **Assert:** `submit_new` re-raises, `update_failed` is logged, and the
    persisted frontier stays behind the `/new` update.
- **Bridge integration ordering test** —
  `test_messages_after_failed_turn_before_new_use_old_session` (optional).
  - **Call under test:** `Bridge.run()` with failing message A, then message B
    before any `/new`.
  - **Setup:** first `FakePi` result fails; next succeeds.
  - **Assert:** B still uses the old session id; the failure did not reset the
    session.

State tests (unit tests of `StateStore` on temp files, plus one bridge
persistence test):

- **Unit/state round-trip test** — `test_state_round_trips_offset_and_sessions`.
  - **Call under test:** `store.save(State(offset=..., sessions={7: "tg-7-1"}))`
    then a new `StateStore(path).load()`.
  - **Setup:** fresh `tmp_path` state file.
  - **Assert:** reloaded offset and int-keyed sessions match.
- **Unit/state session test** —
  `test_session_id_defaults_to_the_chat_id_and_keeps_the_sign`.
  - **Call under test:** `StateStore(path).session_for(-7)`.
  - **Setup:** fresh/missing state file.
  - **Assert:** returns `"tg--7"`.
- **Unit/state session test** — `test_a_persisted_session_wins_over_the_default`.
  - **Call under test:** `store.session_for(7)`.
  - **Setup:** state seeded/persisted with sessions `{7: "tg-7-custom"}`.
  - **Assert:** returns `"tg-7-custom"`, not `tg-7`.
- **Unit/state generation test** —
  `test_start_new_session_increments_and_never_reuses`.
  - **Call under test:** `store.start_new_session(7)` repeatedly; reload the
    same state file in a new `StateStore` between calls as needed.
  - **Setup:** fresh state, then persist/reload to simulate restart.
  - **Assert:** `tg-7-1` -> `tg-7-2`, and after reload the next is `tg-7-3`.
- **Unit/state generation test** — `test_generation_parsing_edge_cases`.
  - **Call under test:** `store.start_new_session(7)`.
  - **Setup:** persisted sessions `{7: "tg-7-2"}` -> next; persisted
    `{7: "custom-id"}` -> next.
  - **Assert:** `tg-7-3`; invalid/non-matching value restarts at `tg-7-1` (state
    the chosen rule in the test).
- **Bridge persistence test** — `test_session_generation_persists_immediately_on_new`.
  - **Call under test:** `Bridge.run()` handling a `/new` update (or `StateStore`
    `start_new_session` + `persist` if testing the store directly).
  - **Setup:** real state file on `tmp_path`; inspect JSON immediately after the
    command is handled.
  - **Assert:** the file contains `"sessions": {"7": "tg-7-1"}` right away.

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
