# L10 — `/stop` out of band

**Depth:** D (behavioural design / concurrency races)
**Reference:** `fff7536` (#7), fixes in `b46af86` — `bridge.py`, `scheduler.py`,
`pi.py`; tests `tests/test_bridge.py` `/stop` section, `test_pi_adapter.py`

## Why this step

A long `pi` turn may go the wrong direction. The human sends `/stop`, then a
correction. `/stop` must:

- end the running turn promptly,
- **keep the queue**, so the correction already queued runs next,
- not queue behind the turn it is meant to stop,
- not turn an intentional stop into a "turn failed" notice or post partial
  output as an answer,
- stop the whole process group (including any tool subprocess), not just `pi`,
- and tell the truth when there is nothing to stop.

## Concepts

### Out-of-band vs in-FIFO

`/stop` is handled directly in `handle_update`, **before** the scheduler
enqueue: it never waits behind the running turn or queued messages. `/new` is
in-FIFO (L9); `/status` is also out-of-band (L11).

Flow:

```text
handle_update:
  filter (_is_for_us)
  command = parse_command(text)
  if command == "stop": handle_stop(update); return
  if command == "new":  scheduler.submit_new(update); return
  scheduler.submit(update)   # everything else, including unknown /commands
```

### `Scheduler.stop(chat_id)`

`STOP_GRACE_SECONDS = 5.0` lives in `scheduler.py` and is the default `grace`.

```python
async def stop(chat_id, grace=STOP_GRACE_SECONDS) -> bool
```

1. Look up the chat's worker. If no worker, no turn, or `turn.completed`:
   return `False`.
2. Mark `turn.stop_requested = True`.
3. Wait for the turn's spawn to settle: `handle = await turn.handle()`.
   `/stop` can arrive before `pi.start()` has returned; `Turn` has an
   `_attached` event and an `attach(handle | None)` method. `attach(None)` means
   the spawn failed — `/stop` must not wait forever for a handle that will never
   exist.
4. If handle is not None: `await handle.terminate(grace)` (SIGTERM to process
   group, wait grace, SIGKILL to group, reap).
5. Return `True`.

The queue is untouched. The worker loop continues after the stopped turn's
`_run_turn` returns, so queued items (including a queued correction) run next.

### What `/stop` replies

- Stopped (or attempted to stop a running turn): **no reply message**. The
  absence of an answer for the stopped turn plus the queued message starting
  (👀) is the signal. (Reference logs `event=stop_requested` with `stopped`.)
- Nothing to stop: reply `"nothing is running"` as a reply to the `/stop`
  message.
- The message `"nothing is running"` is exact; keep it a constant.

### Intentional stop vs failure (the subtle part)

`_run_turn` after `result = await handle.result()` sets
`turn.completed = True` **immediately** — the result is in hand and only
delivery remains. Then:

- If `turn.stop_requested`: log `turn_stopped` (INFO) and return **without
  posting anything** — even if `TurnResult` looks like an abort/failure and even
  if it carries partial text. It was an intentional stop, not an error, and the
  update counts as handled, so the frontier advances past it.
- Otherwise proceed to the normal failure/length/success branch from L5.

Why `turn.completed = True` before delivery matters: `/stop` can arrive while
the answer is already being delivered (`send_message` in flight). At that
point the process has exited; there is nothing to terminate. `stop()` returns
`False` because `turn.completed` is true, `/stop` replies "nothing is running",
and the finished answer is **not** suppressed. If `/stop` marked
`stop_requested` during delivery, the finished answer would be withheld while
`/stop` claimed it stopped something. This is the race the reference test
`test_stop_after_the_process_exited_does_not_suppress_the_finished_answer`
pins.

Second race: `/stop` arrives before `pi.start()` returns. `Turn.handle()` makes
`stop()` wait for the attach; the bridge attaches the handle as soon as the
spawn returns, or `None` on `OSError`. The stop then terminates the just-spawned
handle (or returns cleanly after a failed spawn).

### Passing the `Turn` to `_run_turn`

L8's worker held a bare `Turn()` marker and called `run_message(update,
prompt)`. Now the bridge needs to mutate that same object (`attach`,
`stop_requested`, `completed`), so L10 changes the callback to
`run_message(update, prompt, turn)` and `Bridge._run_turn` accepts the turn.

The worker must set `self.turn` **before** calling `run_message`, so `/stop`
can find a turn that is still spawning, and clear it in `finally`.

### The process group

`terminate(grace)` in `SubprocessTurn`:

- If already exited (`returncode is not None`), it is a no-op (but mark
  terminated so the result reports `aborted`).
- `os.killpg(process_group, SIGTERM)`, ignoring `ProcessLookupError`.
- `await asyncio.wait_for(process.wait(), timeout=grace)`; on timeout,
  `os.killpg(process_group, SIGKILL)` and await `process.wait()`.
- The result reports `aborted=True` when terminated, agent-reported aborted, or
  `stopReason == "aborted"`; a terminated run whose final message has
  `stop_reason == "none"` reports `stop_reason = "aborted"`.

### Aborted failures elsewhere

A turn aborted by the *agent* (not via `/stop`) is still a failure branch
(notice, partial withheld). Only `turn.stop_requested` takes the silent stop
branch. Don't collapse the two into one condition.

## Write these failing tests first

### Create the importable skeleton and fakes first

Add the turn-lifecycle fields, stop callback signature, and constant before
writing the tests. Keep bodies dummy (`raise NotImplementedError`) and
constructors only accepting/storing arguments.

`src/sebastian_telegram/scheduler.py`:

```python
STOP_GRACE_SECONDS = 5.0

class Turn:
    stop_requested: bool
    completed: bool
    # private: _handle, _attached event
    def __init__(self) -> None:
        ...  # set flags/event; no handle attached yet
    def attach(self, handle: TurnHandle | None) -> None:
        raise NotImplementedError
    async def handle(self) -> TurnHandle | None:
        raise NotImplementedError

class Scheduler:
    def __init__(
        self,
        telegram: Telegram,
        logger: logging.Logger,
        run_message: Callable[[Update, str, Turn], Awaitable[None]],
        start_new_session: Callable[[Update], Awaitable[None]],
        *,
        secret: Secret | None = None,
    ) -> None:
        ...
    async def stop(self, chat_id: int, grace: float = STOP_GRACE_SECONDS) -> bool:
        raise NotImplementedError
```

`run_message` now takes `(update, prompt, turn)`; the worker sets `self.turn`
before calling it and clears it in `finally`.

`src/sebastian_telegram/bridge.py`:

```python
NOTHING_RUNNING = "nothing is running"

async def _run_turn(self, update: Update, prompt: str, turn: Turn) -> None:
    raise NotImplementedError
```

`_handle_stop` is an internal helper (no test imports it); `handle_update`
routes `"stop"` before the scheduler. `pi.py`'s existing `TurnHandle` protocol
(`terminate(grace: float) -> None`) already has the shape this lesson needs.

Extend the test doubles before the tests:

- `FakeTelegram` gains `send_gate` (an `asyncio.Event` that blocks
  `send_message` until released) and `send_started` (an `asyncio.Event` set when
  `send_message` begins). Set `send_gate` before the trigger so delivery can be
  held in flight while `/stop` is sent.
- For the optional pre-spawn race test, let `FakePi.start` wait on an event
  (e.g. a `spawn_gate`/`start_gate`) before creating/attaching its handle so
  `/stop` can arrive before `start()` returns.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

In `tests/test_bridge.py` (bridge integration/race tests: real
`Bridge`/`Scheduler`, real `StateStore` on `tmp_path`, in-memory fakes, no
HTTP/subprocess):

- **Bridge integration test** —
  `test_stop_ends_the_running_turn_without_a_failure_notice_or_partial_output`.
  - **Call under test:** `Bridge.run()` with turn 1 held, then `/stop` update.
  - **Setup:** `FakePi.hold()` holds turn 1; `FakePi` handle's eventual result
    has non-empty abort-looking text; send `/stop` while held.
  - **Assert:** both tasks finish within ~2 s; handle `terminated is True`; no
    `send_message` and no `send_document` calls.
- **Bridge integration race test** —
  `test_stop_after_the_process_exited_does_not_suppress_the_finished_answer`.
  - **Call under test:** `Bridge.run()` with delivery held inside
    `send_message`, then `/stop`.
  - **Setup:** set `FakeTelegram.send_gate`; wait for `send_started` (result is
    in hand, delivery in flight); send `/stop`; release gate.
  - **Assert:** the finished answer is delivered **and** `/stop` replied
    `"nothing is running"`; handle `terminated is False`.
- **Bridge integration test** — `test_the_queued_correction_still_runs_after_stop`.
  - **Call under test:** `Bridge.run()` with turn 1 held, queued message 2
    (`"do this instead"`), then `/stop`.
  - **Setup:** message ids such that message 2 has `reply_to=2`; release/gather
    all tasks.
  - **Assert:** sessions `["tg-7", "tg-7"]`; prompts `["wrong direction",
    "(sent while you were working: do this instead)"]`; only the correction's
    answer is sent with `reply_to=2`.
- **Bridge integration test** — `test_stop_works_with_a_botname_suffix`.
  - **Call under test:** `Bridge.run()` holding a turn, then
    `/stop@sebastian_bot`.
  - **Setup:** held turn; bot-suffixed stop update.
  - **Assert:** turn handle is terminated and no reply message is sent.
- **Bridge integration test** — `test_stop_while_idle_replies_that_nothing_is_running`.
  - **Call under test:** `Bridge.run()` with one `/stop` update and no running
    turn.
  - **Setup:** idle chat, no `FakePi` started.
  - **Assert:** no pi start; one sent message with text `"nothing is running"`
    and `reply_to` equal to the `/stop` message's id.
- **Bridge integration test** — `test_stop_is_not_forwarded_to_the_agent`.
  - **Call under test:** `Bridge.run()` with `/stop` while a turn is running
    (or idle).
  - **Setup:** allowlisted chat; record `FakePi.started`.
  - **Assert:** `/stop` never starts a pi turn.
- **Bridge integration test** —
  `test_stop_in_a_chat_off_the_allowlist_is_ignored_silently`.
  - **Call under test:** `Bridge.run()` with `/stop` from a non-allowlisted
    chat.
  - **Setup:** allowlist only chat 7; stop from chat 99.
  - **Assert:** no send and no pi start.
- **Bridge integration test** —
  `test_stop_only_signals_the_running_turn_of_its_own_chat`.
  - **Call under test:** `Bridge.run()` with chat 7 running and `/stop` from
    chat 8.
  - **Setup:** both chats allowlisted; chat 7 held; stop from chat 8; then
    release chat 7.
  - **Assert:** chat 8 gets `"nothing is running"` with its message id; chat 7
    handle `terminated is False`; releasing chat 7 still delivers its answer.
- **Bridge integration race test (optional)** —
  `test_stop_before_the_spawn_attaches_terminates_the_new_handle`.
  - **Call under test:** `Bridge.run()` where `FakePi.start` is blocked on an
    event, then `/stop`, then release spawn.
  - **Setup:** use the `FakePi` spawn gate so `/stop` reaches `Scheduler.stop`
    before `start()` returns.
  - **Assert:** once spawn releases, the attached handle is terminated and both
    tasks settle without deadlock.
- **Bridge integration race test** — `test_stop_after_a_failed_spawn_does_not_hang`.
  - **Call under test:** `Bridge.run()` with `FakePi.fail_next` holding an
    `OSError`, racing a `/stop`.
  - **Setup:** spawn fails (so `attach(None)` must happen); `/stop` arrives
    around the same time.
  - **Assert:** both tasks settle promptly; stop does not wait forever for a
    handle.
- **Bridge integration/frontier test** —
  `test_a_stopped_turn_does_not_fail_the_update_or_stall_the_frontier`.
  - **Call under test:** `Bridge.run()` with a running turn stopped by
    `/stop`, using a real `StateStore`.
  - **Setup:** held turn, `/stop`; after settle inspect persisted state offset.
  - **Assert:** the stopped turn's update counts as handled (frontier advances
    past it) even though nothing was posted.

In `tests/test_pi_adapter.py` (subprocess integration tests with fake `pi`):

- Keep L3's `test_terminate_kills_the_whole_process_group` green.
- **Subprocess termination test** —
  `test_terminate_before_exit_is_a_noop_after_exit`.
  - **Call under test:** `handle.terminate(grace=...)` twice / after normal
    completion, then `handle.result()`.
  - **Setup:** quick fake `pi` with `final_text.jsonl`.
  - **Assert:** no error; result is unchanged (except the terminated flag if
    set before exit).
- **Subprocess termination test** —
  `test_a_terminated_run_reports_aborted_and_stop_reason_aborted`.
  - **Call under test:** `handle = await pi.start(...)`; `await
    handle.terminate(grace=...)`; `result = await handle.result()`.
  - **Setup:** long `FAKE_PI_SLEEP` with no final message emitted.
  - **Assert:** `result.aborted is True` and `result.stop_reason == "aborted"`.

## Build it

- `scheduler.py`:
  - `Turn` (from its L8 empty marker) gains `stop_requested`, `completed`,
    `_handle`, `_attached` event, `attach(handle|None)`, `async handle()`.
  - `STOP_GRACE_SECONDS = 5.0` and
    `Scheduler.stop(chat_id, grace=STOP_GRACE_SECONDS) -> bool` as above.
  - Change the `run_message` callback to `(update, prompt, turn)`; the worker
    sets `self.turn = Turn()` before calling it, keeps it set until
    `run_message` returns (so stop can find it), and clears it in `finally`.
- `bridge.py`:
  - `Bridge._run_turn` now accepts the `turn` argument from the scheduler.
  - `NOTHING_RUNNING = "nothing is running"`.
  - Add `command = parse_command(update.text or "")` routing in
    `handle_update`: `"stop"` is handled here out of band (before the
    scheduler), `"new"` remains the in-FIFO marker from L9, everything else
    goes to `scheduler.submit`.
  - `_handle_stop(update)`: `stopped = await scheduler.stop(chat_id)`; log
    `stop_requested` with chat/update/stopped; if not stopped,
    `send_message(chat_id, NOTHING_RUNNING, reply_to=update.message_id)`.
  - `_run_turn`: attach handle in try/except `OSError` (attach None, send
    `turn failed to start: <scrubbed>` notice, log `turn_spawn_failed`);
    after `await handle.result()`, set `turn.completed = True`; if
    `turn.stop_requested`, log `turn_stopped` and return; else L5 branches.
- `pi.py`:
  - `terminate` uses `killpg` + grace + `killpg(SIGKILL)`, idempotent, safe
    after exit; sets `_terminated` before signalling.
  - `_wait` computes `aborted` and `stop_reason` with the rules above.
- Note: do not add `/status` yet; a `/status` message is forwarded as text.

## Verify

### Automated

`pytest tests/test_bridge.py tests/test_pi_adapter.py` green. Race tests should
use `asyncio.Event` gates and `wait_for(..., timeout=...)`, never sleeps.

### Live check (real Telegram + real `pi`)

Start the service. Send a long request, e.g. "Use the bash tool to sleep 60
seconds, then answer done." Wait a couple of seconds until the turn is running
(log `event=turn_start`), then send `/stop`:

- Within a few seconds the chat returns to idle (send a new message and see
  it picked up immediately; `/status` arrives in L11).
- No error notice and no partial answer appear for the stopped turn.
- Check `ps` / logs: the `pi` child (and its `sleep` grandchild) are gone.
- Send `/stop` again while idle: reply `nothing is running`.

Then check the queue-preserving property: send the slow request, immediately
send a correction ("Actually just reply corrected."), then `/stop`. The stopped
turn posts nothing; the correction runs next and its answer arrives with the
queued framing visible to the agent.

## If you get stuck

- `killpg` raises `ProcessLookupError` if the group already died: suppress it.
- Deadlock when `/stop` arrives before `start()` returns: you must attach (or
  attach None) exactly once and wake `handle()`.
- Finished answer suppressed: check the order of `turn.completed = True` and
  the `stop_requested` check, and that `stop()` returns False when completed.
- Queued correction vanished: check `stop()` doesn't touch the queue or cancel
  the worker task.
- The worker's `self.turn` must be set *before* `run_message` awaits spawn, so
  `/stop` can see a turn that is still spawning.
- `test_stop_after_the_process_exited...` needs delivery gated inside the
  in-flight send; `FakeTelegram.send_started` + `send_gate` are made for this.

## Reference

`fff7536` — `src/sebastian_telegram/{bridge,scheduler,pi}.py`,
`tests/test_bridge.py` (`/stop` tests), `tests/test_pi_adapter.py`.
`b46af86` fixes the completion race and failed-spawn attach.
