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

Extend `tests/fakes.py` for the delivery race: `FakeTelegram` gains
`send_gate` (an `asyncio.Event` that blocks `send_message` until released)
and `send_started` (an `asyncio.Event` set when `send_message` begins). These
let a test hold delivery in flight while sending `/stop`.

In `tests/test_bridge.py`:

- `test_stop_ends_the_running_turn_without_a_failure_notice_or_partial_output`
  — hold turn 1; send `/stop`; both tasks finish within ~2 s; the handle is
  `terminated`; no messages and no documents sent (even though the result text
  is non-empty and looks like an abort).
- `test_stop_after_the_process_exited_does_not_suppress_the_finished_answer` —
  gate `send_message` so the turn's result is in hand and delivery is in
  flight; send `/stop`; release gate; assert the finished answer is delivered
  **and** `/stop` replied `nothing is running`; handle `terminated is False`.
- `test_the_queued_correction_still_runs_after_stop` — hold turn 1, queue
  message 2 (queued framing), then `/stop`; gather; sessions `["tg-7", "tg-7"]`;
  prompts `["wrong direction", "(sent while you were working: do this
  instead)"]`; only the correction's answer is sent (`reply_to=2`).
- `test_stop_works_with_a_botname_suffix` — `/stop@sebastian_bot` terminates
  the turn, no reply.
- `test_stop_while_idle_replies_that_nothing_is_running` — no pi starts;
  sent message text `"nothing is running"`, `reply_to` the `/stop` message id.
- `test_stop_is_not_forwarded_to_the_agent` — `/stop` never starts a pi turn.
- `test_stop_in_a_chat_off_the_allowlist_is_ignored_silently` — no send, no pi.
- `test_stop_only_signals_the_running_turn_of_its_own_chat` — chat 7 running,
  `/stop` from chat 8 replies `nothing is running` to chat 8; chat 7's handle
  not terminated; releasing chat 7 still delivers its answer.
- `test_stop_before_the_spawn_attaches_terminates_the_new_handle` — optional
  direct race test: make `FakePi.start` wait on an event, send `/stop`, release
  spawn, assert handle terminated and no deadlock.
- `test_stop_after_a_failed_spawn_does_not_hang` — `FakePi.fail_next` raises
  `OSError`; `/stop` races; both settle promptly.
- `test_a_stopped_turn_does_not_fail_the_update_or_stall_the_frontier` — the
  update for a stopped turn is considered handled (frontier advances) even
  though nothing was posted.

In `tests/test_pi_adapter.py`:

- Keep L3's process-group termination test green; add:
- `test_terminate_before_exit_is_a_noop_after_exit` — call `terminate` twice /
  after normal completion; no error, result unchanged (except terminated flag
  if set before exit).
- `test_a_terminated_run_reports_aborted_and_stop_reason_aborted` — long fake
  `pi` terminated with no final message yields `aborted=True`,
  `stop_reason="aborted"`.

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
