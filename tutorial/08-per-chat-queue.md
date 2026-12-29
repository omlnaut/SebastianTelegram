# L8 — One worker per chat

**Depth:** D (behavioural design / concurrency)
**Reference:** `0e1dadc` (#6) — `scheduler.py`, `bridge.py`, `telegram.py`;
tests `tests/test_bridge.py` queue section, `tests/test_telegram_adapter.py`,
`tests/fakes.py`

## Why this step

Two problems with the sequential loop:

1. A long `pi` turn in one chat blocks polling entirely, delaying other chats
   (and `/stop`).
2. Running two messages concurrently on one chat would spawn two `pi`
   processes on the same session id. There is no lock in `pi`: two concurrent
   runs on one session id forked the transcript into two leaves (one dead
   branch), and both exited 0.

The fix is structural: **one worker task per chat, owning a FIFO queue**. A
chat never has two `pi` processes at once; chats never block each other. It is
impossible to violate the rule by forgetting a lock, because there is only one
consumer of a chat's queue.

Queued work lives in memory only; losing it on restart is accepted for v1.

## Concepts

### Dispatch without blocking

The poll loop must not await a turn. For each update it opens a task that
handles the update; the poll loop immediately returns to polling. Keep a set of
pending tasks and cancel/gather them on shutdown. The frontier logic from L7
wraps each update task end-to-end, so a queued message's frontier advances
only when its own turn completes.

Cancellation nuance: cancelling the bridge must not turn into an unhandled
exception log; re-raise `CancelledError`.

### Scheduler, worker and the arrival-time decision

```text
Scheduler
  _workers: dict[chat_id, _ChatWorker]
  submit(update)         # enqueue message, mark it, wait for its turn
  react(update, emoji)   # best-effort reaction

_ChatWorker
  queue: asyncio.Queue[QueuedMessage]
  turn: Turn | None
  task: Task | None
  busy: turn is not None or not queue.empty()
```

`submit_new`/control markers arrive in L9, `stop` in L10, and
`status`/`ChatStatus` plus the queue-depth counter in L11; don't add
placeholders for them yet.

`submit(update)`:

1. Get or create the chat's worker (start its task if absent/finished).
2. **Without awaiting between these steps**, read `queued = worker.busy`, build
   the item (framing the prompt if queued), and `worker.put(item)`. Arrival
   order is queue order; "busy" is the state at arrival.
3. Mark the message with a reaction: `⏳` if queued, `👀` if immediate.
   Best-effort: a failure is logged `reaction_failed`, never fatal.
4. Wait for `item.done` (a future), which resolves to the exception that
   escaped handling, or `None`. If an exception, re-raise it so the update's
   frontier stays behind it. The worker still drains the queue.

Worker loop:

- `await queue.get()`.
- For a queued message, **wait until the enqueue-time reaction call has
  settled** (an `asyncio.Event` set in a `finally` around the reaction in
  `submit`) before setting 👀 — otherwise the 👀 call could arrive before ⏳
  and Telegram would show only one or the wrong order.
- Set `turn = Turn()`, run the message, clear `turn` in `finally`.
- `queue.task_done()`; resolve `item.done` with any failure; if the queue is
  empty, set `task = None` and return. No `await` between checking empty and
  returning, and `submit` enqueues before it looks for a worker, so an item
  cannot be stranded between the two. (The next submit starts a fresh worker.)

An item whose handling raises must not wedge the chat: the exception is
captured into `item.done` and the loop continues. This is also how a failed
turn or delivery keeps its own update unhandled while later messages run.

### Reactions

Extend the `Telegram` Protocol and `BotApiClient` with `set_reaction` now:

```python
async def set_reaction(self, chat_id: int, message_id: int, emoji: str) -> None: ...
```

It posts `setMessageReaction` with
`{"chat_id": ..., "message_id": ..., "reaction": [{"type": "emoji", "emoji": emoji}]}`.
Add an adapter test that pins that payload shape.

- Enqueued behind work: `⏳` (`HOURGLASS`).
- Picked up (immediate, or once a queued message starts): `👀` (`EYES`).
- A queued message gets both in order: ⏳ at enqueue, 👀 when its turn starts
  (replacing ⏳).
- `setMessageReaction` needs a `message_id`; if either chat or message id is
  missing, skip.
- Failures are logged and swallowed.

### Queued-message framing

The agent should read a late message as a correction, not a new topic:

- Immediate message: prompt is the text verbatim.
- Queued message: prompt is `(sent while you were working: <text>)`.

`frame_prompt(text, *, queued)` implements this; the decision `queued` is fixed
at arrival and passed with the item. (A message arriving while earlier messages
wait but no turn is running is still marked queued — "busy" includes a
non-empty queue.)

### `Turn` marks the one running turn

L8 introduces a minimal `Turn` marker object, held in `worker.turn` while a
turn runs. It has no fields yet; its job right now is to be the single source
of truth for "is a turn running?" (`worker.busy` and later `/status` derive
from `worker.turn is not None`, never from a parallel boolean). The worker
creates `Turn()` when it starts an item and clears it in `finally`. L10 adds
stop/completion state and the turn-handle rendezvous; L11 adds the monotonic
start stamp `/status` needs.

## Write these failing tests first

Extend `tests/fakes.py`:

- `FakePi` gains per-session active tracking (`max_active_by_session`),
  `hold(count)`/`release(index)`/`release_all()` gates, `wait_for_starts(count)`,
  and a `fail_next` queue of exceptions raised from `start()`.
- `FakeTelegram.set_reaction` appends `(chat_id, message_id, emoji)` and yields
  (`await asyncio.sleep(0)`) so interleavings are honest; optional
  `reaction_error` to test best-effort.

In `tests/test_telegram_adapter.py`:

- `test_set_reaction_sends_one_emoji` — exact payload shape above; no token
  leak in errors.

Tests in `tests/test_bridge.py`:

- `test_a_second_message_arrives_while_the_first_is_running` style tests: hold
  turn 1 open; submit message 2; assert message 2 is queued (⏳ reaction), not
  started, then release turn 1 and assert order, prompts and answers.
- `test_two_messages_in_one_chat_never_run_two_pi_processes_at_once` — with
  gates or `max_active_by_session`, assert maximum active per session is 1,
  and both prompts are delivered in order.
- `test_a_queued_message_is_framed_as_sent_while_you_were_working` — second
  prompt starts with `(sent while you were working: `; first is verbatim.
- `test_an_immediate_message_is_marked_eyes_and_a_queued_one_hourglass_then_eyes`
  — inspect `FakeTelegram.reactions` order. For the queued one, ⏳ comes
  before 👀 even when the reaction call yields.
- `test_a_failed_reaction_does_not_block_the_turn` — set `reaction_error`;
  message still answered, `reaction_failed` logged at WARNING.
- `test_a_long_turn_in_one_chat_does_not_delay_another_chat` — hold chat A's
  turn; submit chat B's message; assert B is answered while A is still held.
- `test_polling_continues_while_a_turn_is_running` — hold a turn; the poll loop
  still calls `get_updates` for the next batch.
- `test_a_failed_item_does_not_wedge_the_chat_queue` — first turn raises or
  fails; a later queued message still runs and is answered.
- `test_a_failed_turn_leaves_its_update_unhandled_while_the_queue_drains` —
  re-exercise the L7 frontier rule with the real queue: first message fails
  while a second is queued; the second still answers, the failed update stays
  unhandled.
- `test_messages_sent_before_and_after_still_run_in_arrival_order` — verify
  order by inspecting `FakePi.started` prompts.
- `test_one_worker_per_chat_ends_when_drained` — indirectly: idle chat's worker
  task completes, next submit starts a new one (you can inspect
  `scheduler._workers[chat].task` or assert via behaviour; keep tests mostly
  black-box).

## Build it

- `telegram.py`: add `set_reaction` to the Protocol and `BotApiClient`; its
  retries from L6 already apply because `_call` is shared, so add
  `setMessageReaction` to `_IDEMPOTENT_METHODS` now that the method exists.
- `scheduler.py`:
  - Constants `HOURGLASS = "⏳"`, `EYES = "👀"`, `QUEUED_PREFIX = "sent while
    you were working: "` (the stop grace constant arrives in L10).
  - `frame_prompt`, `QueuedMessage` (update, prompt, queued, `done` future,
    `marked` event), `Turn` (empty marker for now), `_ChatWorker`, `Scheduler`.
  - Callback passed into `Scheduler`: `run_message(update, prompt)`
    (implemented in `Bridge`). `start_new_session` arrives in L9.
  - `Scheduler.react` wraps `telegram.set_reaction`, logging `reaction_failed`
    through `scrub_exception`; pass `secret=config.token` into the scheduler so
    the worst-case error never leaks the token.
- `bridge.py`:
  - Construct a `Scheduler` with `self._run_turn`; `_run_turn` keeps its
    `(update, prompt)` signature until L10 needs the turn object.
  - `_dispatch(update)` creates a task running `_handle_update_safely`.
  - `_handle_update_safely` awaits `handle_update`, which now simply calls
    `scheduler.submit(update)` for normal messages (plus filters); frontier
    updates as in L7.
  - `run()` still polls and advances runtime offset/unhandled set before
    dispatching. Cancel/gather `_pending` in `finally`.
- `pi.py` / `FakePi` `terminate` stays ready for L10.

Do not add commands yet (`/new`, `/stop`, `/status` come next); a slash command
still behaves as ordinary text at this point.

## Verify

### Automated

`pytest tests/test_bridge.py tests/test_telegram_adapter.py` green. Pay
attention to tests that use gates: they should assert "not yet answered" while a gate is closed, using event
waits rather than arbitrary sleeps.

### Live check (real Telegram + real `pi`)

Run the service and, from your phone, send two messages quickly while the first
requires some work (e.g. "run a sleep 15 via bash, then reply done", then
immediately "actually call it 20 seconds"). Watch:

- The first message gets 👀; the second gets ⏳ and, once it starts, 👀.
- The first answer arrives, then the second turn starts. Prompts are not
  logged; to check the framing, have the second message ask the agent whether
  it saw the phrase `sent while you were working` in its instruction.
- In the session file under `~/vault` (the `pi` session storage), the
  transcript is a single linear branch (no two leaves).
- Echo a second chat (if you have another allowlisted chat) and confirm it is
  not blocked by the first.

## If you get stuck

- ⏳/👀 ordering flake: the reaction call yields; make sure `submit` awaits the
  enqueue reaction before setting `item.marked`, and the worker waits on
  `marked` before calling 👀. Don't rely on task scheduling order.
- Stranded item: if `submit` awaits something between checking for a worker and
  `put`, a worker could exit right then. Enqueue first (or synchronously with
  no awaits), and check the worker after.
- Failure swallowing: if the worker catches an exception but sets `done` with
  `None`, the frontier advances past a failed update. Always put the exception
  in `done`.
- `CancelledError` inherits from `BaseException` in modern Python, not
  `Exception`, so a plain `except Exception` won't swallow it — still,
  re-raise explicitly for clarity.
- Don't hold a global lock; the per-chat worker is the lock.

## Reference

`0e1dadc` — `src/sebastian_telegram/{scheduler,bridge}.py`,
`tests/test_bridge.py` (queue/reaction tests), `tests/fakes.py`.
