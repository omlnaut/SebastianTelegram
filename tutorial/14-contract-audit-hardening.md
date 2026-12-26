# L14 — Contract audit & hardening

**Depth:** D (adversarial testing, invariants, race auditing)
**Reference:** `b46af86` — review fixes across `config.py`, `main.py`,
`telegram.py`, `bridge.py`, `scheduler.py`, `secret.py` and the tests

## Why this step

The slices work individually, but the real failures in this project live in the
seams between them: a retry loop in two layers, a failed update that looks
handled, a `/stop` that races delivery, a state path validated in the wrong
directory, a token that escapes through an exception URL. The reference
implementation went through a review pass (`b46af86`) that found exactly these
kinds of holes.

This lesson is not a new feature. It is a structured adversarial audit of the
cross-lesson contract you have built. You will turn every promise into a
failing or guarding test, hunt for violations, and fix what you find. Testing
is the main subject here: the audit checklist is the deliverable.

## Concepts in depth

### Audit from promises, not from implementation

A useful review starts with the externally visible contract, not with reading
your code line by line. The final system promises:

1. **Process model:** one `pi` subprocess per turn, `cwd=~/vault`, session id
   `tg-<chat>` or `tg-<chat>-<generation>`, one session per chat.
2. **Exclusion:** never two `pi` processes on one session id.
3. **Silent filtering:** unknown chats, bot senders, non-text and empty text
   are ignored, with no reply and no prompt text logged.
4. **Answer shape:** exactly one answer per handled message: plain text up to
   3 500 chars, an exact UTF-8 `.md` document beyond that.
5. **Command semantics:** `/new`, `/stop`, `/status` work with or without
   `@botname`; `/new` is in FIFO order, `/stop` and `/status` are out of band.
6. **Secret hygiene:** the token never appears in argv, child environment,
   logs, exception text, config repr, state/env files or journal.
7. **Delivery safety:** transport failures never send the same message twice.
8. **Durability:** state survives restarts; in-memory queued work does not.
9. **Honesty:** failures are notices, truncation is labelled, no partial answer
   is passed off as final, and the queue keeps moving after a failure.
10. **Supervision:** the service fails fast on misconfiguration and comes back
    after a kill.

For each promise, ask three questions:

- What is the observation point where I can test it? (port, HTTP request,
  process table, file mode, log line, state file)
- What is the most likely way the mechanism breaks under a race or a restart?
- What would make the failure *silent* rather than loud?

### The review findings as a case study

Read the `b46af86` commit message and diff **after** attempting the tests
below. It identified these classes of bug:

1. **State path validation in the wrong place.** `SEBASTIAN_TELEGRAM_STATE_PATH`
   may point outside `SEBASTIAN_TELEGRAM_STATE_DIR`. Probing the default state
   directory and then writing to a different path can let startup succeed and
   the first save fail. Validate/write-probe `state_path.parent`.
2. **Testing config in isolation instead of through the startup seam.** Calling
   `load_config()` in a test doesn't prove that the real entrypoint turns
   `ConfigError` into a clean nonzero exit before polling. Exercise `serve()` /
   `cli()`.
3. **Retry ownership split across layers.** If the bridge retries `getUpdates`
   while the adapter also retries, delays multiply and log noise hides the real
   policy. The adapter owns retries; the bridge logs a terminal poll failure
   once and continues.
4. **Narrowing update types.** Sending `allowed_updates` can silently disable
   update types other tools depend on. Ask for everything and filter in core.
5. **Swallowing failure into a completed status.** A queued worker that catches
   an exception and resolves `item.done` with `None` makes the update look
   handled; the frontier advances and a failed message is never re-delivered.
   The exception itself must be handed back to the submitter.
6. **`/stop` racing a finished turn.** If `/stop` marks a turn stopped while
   its answer is already being delivered, the finished answer is suppressed and
   `/stop` claims it stopped something that already ended. Mark `completed`
   when the result is in hand and have `stop()` return `False` after that.
7. **Consistency and single source of truth.** Duplicated running flags can
   disagree; a prefixed private constant, one `scrub_exception` helper and
   `worker.turn is not None` remove whole classes of drift.

### Frontier trade-off with concurrent chats

The persisted frontier is a single `offset`. If update 10 fails and update 11
succeeds, you cannot confirm 11 without confirming 10, so the frontier stays at
10. On restart Telegram re-delivers 10 (desired) and also 11 (duplicate answer,
accepted). The choice is deliberate: **at-least-once for unhandled updates**
rather than at-most-once for answers. Write this trade-off down and test it
with two chats.

### Races worth re-testing explicitly

- `/stop` arrives **before** `pi.start()` returns. The turn must wake the
  pending stop when the handle attaches, or when spawn fails (`attach(None)`).
- `/stop` arrives **after** `handle.result()` returns but during delivery. The
  finished answer must still be sent and `/stop` must say `nothing is running`.
- A queued message's 👀 reaction must never overtake its ⏳ reaction.
- A worker draining its queue must not strand an enqueue between checking for a
  worker and its exit — enqueue before looking for a worker, with no await in
  between.
- A failed update must keep the chat's queue moving while the persisted
  frontier stays behind it.

### Adversarial test style

- Prefer deterministic gates (`asyncio.Event`) over sleeps; wrap awaits in
  `wait_for(..., timeout)` so a deadlock fails the test instead of hanging.
- Assert on *absence* as well as presence: no token, no duplicate send, no
  second `pi` start, no prompt text in logs.
- Use a fresh temp state path per test; never trust ordering between tests.
- Parameterise boundary values (3 500/3 501, permission bits, generation
  parsing) rather than testing one example.
- When a test already passes, check it is actually exercising the edge (e.g.
  the gate is really closed when you assert "not sent yet").

## Write these failing tests first

Some of these may already pass from earlier lessons; if so, verify they are
genuinely testing the edge. If any fails, you have found a real hole — fix it
in this lesson.

### Config and startup seam

- `test_explicit_state_path_outside_state_dir_is_probed_on_its_own_parent` —
  `STATE_DIR` points somewhere writable, `STATE_PATH` points under a path whose
  parent is a regular file; `load_config` raises `ConfigError` mentioning the
  path. Then make that parent writable and assert startup succeeds and uses the
  explicit path.
- `test_serve_fails_before_any_poll_on_each_misconfiguration` — parameterise
  missing token file, loose token mode, invalid allowlist, unwritable state
  path; call `serve(env)` with a fake/instrumented config and assert
  `ConfigError` before any `get_updates`.
- `test_cli_exits_one_without_traceback_on_config_error` — capture stderr;
  assert the `sebastian-telegram:` prefix and no `Traceback`.
- `test_shipped_env_file_boots_a_valid_configuration` (if you did L13) still
  holds after any config changes.

### Retry ownership and protocol

- `test_bridge_does_no_retry_of_its_own_when_polling_fails` — `FakeTelegram`
  raises `TelegramError` on each poll; assert each call corresponds to one loop
  iteration (no hidden sleep/retry inside `Bridge`), one `poll_failed` log per
  terminal poll, and a later successful poll still works. A recording sleeper
  in the adapter should show retry delays only from the adapter.
- `test_get_updates_never_sends_allowed_updates` — inspect recorded request
  bodies from the local fake Bot API for every method.
- `test_a_429_retry_after_is_not_multiplied_by_a_bridge_retry` — 429 then
  success: exactly two server requests and one wait, not a storm.
- `test_a_failed_delivery_does_not_retry_send_message_and_leaves_update_unhandled`
  — `sendMessage` raises an ambiguous transport error; server saw one request;
  update remains unhandled at the frontier.
- `test_poll_failure_during_backlog_drain_retries_drain_not_service_loop` —
  drain poll fails once, then returns backlog; the backlog is discarded and
  the first serving poll uses the resulting offset.

### Frontier, queue and failure propagation

- `test_a_failed_queued_turn_does_not_look_handled_and_the_queue_drains` —
  message A runs and fails; message B was queued behind A; B still runs and is
  answered; persisted frontier stays at/before A's update id.
- `test_a_failed_marker_or_turn_still_advances_other_chats` — chat 7 update
  fails; chat 8 update succeeds; frontier is min(unhandled), and chat 8's
  answer is delivered.
- `test_two_chats_with_out_of_order_failures_keep_earliest_frontier` — fail
  update 10, succeed 11; persisted offset is 10; after restart 10 is
  re-delivered and 11 may be answered again (assert the deliberate trade-off,
  not a surprise duplicate).
- `test_a_worker_failure_does_not_wedge_or_strand_the_next_enqueue` — rapid
  enqueues while the first turn fails; every item is either handled or left
  unhandled, none silently dropped.
- `test_failure_notice_is_scrubbed_even_when_stderr_contains_the_token`.

### `/stop` races and completion

- `test_stop_after_result_is_in_hand_but_before_delivery_finishes_keeps_the_answer`
  — gate `sendMessage`; let the turn result resolve; send `/stop`; release
  delivery; assert the answer is delivered, `/stop` says `nothing is running`,
  and `terminate()` was not called. (Re-check the ordering of
  `turn.completed = True` and the `stop_requested` branch.)
- `test_stop_before_spawn_attaches_terminates_when_spawn_resolves` and
  `test_stop_after_failed_spawn_settles_without_waiting_forever` — gates around
  `FakePi.start`.
- `test_stop_keeps_the_queue_and_only_its_own_chat` — already from L10; keep
  the assertions focused on queue survival and cross-chat isolation.

### Reactions and command edge cases

- `test_queued_reactions_are_ordered_hourglass_then_eyes_for_every_item` —
  queue two messages behind a held turn; release; assert the reaction sequence
  per message has ⏳ before 👀 (not just the first).
- `test_a_failed_reaction_never_prevents_the_answer` — parameterise failure on
  the enqueue reaction and on the pickup reaction.
- `test_unknown_chats_cannot_use_new_stop_or_status` — parameterise each
  command from a non-allowlisted chat: no send, no state change, no pi start.
- `test_parse_command_handles_bot_suffix_case_and_whitespace` — `/new`,
  `/new@bot`, `/NEW` (not matched), `/new extra`, leading whitespace; document
  what is forwarded to `pi`.

### Secret and state audit

- `test_token_absent_from_every_artefact` — run the real-process test (L12) or
  reuse its log: assert the token value is not in logs, recorded fake-`pi`
  argv or environment, config repr, state file, or env file; state file mode
  `600`.
- `test_corrupt_or_missing_state_at_restart_reinitialises_and_does_not_crash`
  — restart with garbage state; logs `state_reinitialised`, service runs, and
  a fresh start drains the backlog rather than answering old messages.
- `test_a_finished_turn_is_never_reported_as_running` — after an answer is
  delivered, `/status` says idle; while delivery is in flight, document your
  chosen status semantics and test it consistently with `/stop`'s rule.

## Build it

This lesson starts with **fixing what failed**, not adding scaffolding. Typical
fixes correspond to the review classes above:

- **Config:** probe `state_path.parent`; keep `STATE_DIR` as default parent
  only; ensure config tests cover both.
- **Startup seam:** keep `build_service` as the only wiring; make `serve(env)`
  accept an explicit env mapping; catch only `ConfigError` in `cli()` for the
  clean exit path.
- **Retries:** ensure `Bridge._poll` has no retry loop/sleep; it catches
  `TelegramError`, logs once, returns `None`; callers continue. Adapter is the
  only retry owner. Do not send `allowed_updates`.
- **Queue/frontier:** resolve `item.done` with the caught exception (or `None`
  only for true success); re-raise it in `submit`/`submit_new` so
  `_handle_update_safely` leaves the update unhandled. Never swallow a failure
  into a successful completion.
- **Turn lifecycle:** set `turn.completed = True` immediately after
  `handle.result()` returns, before any delivery; `Scheduler.stop` returns
  `False` when `turn is None or turn.completed`; `_run_turn` checks
  `turn.stop_requested` after setting `completed`.
- **Single source of truth:** `worker.busy` and `ChatStatus.running` both
  derive from `worker.turn is not None`; don't keep a parallel boolean.
- **Scrubbing:** use one `scrub_exception` helper everywhere
  (`poll_failed`, `update_failed`, `turn_spawn_failed`, `reaction_failed`,
  failure notices, `TelegramError`); keep the logging filter as backstop.
- **Constants:** private constants have a leading underscore (`_MAX_MESSAGE_CHARS`,
  `_NOTICE_TAIL_LIMIT`); avoid orphan comments and inconsistent defaults
  (`truncated = False` once before the branch).
- **Reaction ordering:** enqueue-time reaction awaits before setting
  `marked`; worker waits on `marked` before 👀.

Refactoring is allowed where it removes a class of bug (e.g. one helper instead
of repeated `f"{type(exc).__name__}: {exc}"`), but do not add features or
dependencies.

## Verify

### Automated

- Full `pytest` suite green, including the slow real-process restart test.
- Run the audit tests repeatedly (at least a few times) to smoke out
  scheduling-order flakes; replace any sleep-based test with a gate.
- Check coverage of the contract list above: every promise has at least one
  test naming the behaviour it protects.

### Manual / differential check

- Read the `b46af86` commit diff now. For each fix, find the corresponding test
  in your suite (or add one). If the reference fixed something your
  implementation does differently, decide whether your choice still satisfies
  the contract and pin it with a test.
- Re-run the live Telegram checks from L5 (long document), L8 (two quick
  messages), L10 (`/stop` with queued correction), and L11 (`/status` mid-run),
  plus the on-host acceptance script if you have systemd. The audit is done
  when the contract holds on the real system, not only in-process.

## If you get stuck

- A race test hangs: your gate is never released on the failure path, or the
  code under test awaits an event that a failed spawn never sets
  (`attach(None)`).
- Frontier test flakes: assert state after the `handle_update`/`submit` task
  completes, not after the send appears — persistence happens at update
  completion.
- You "fixed" a bug by changing a test expectation: stop and check whether the
  contract in the README/GLOSSARY still holds. The contract is the spec; tests
  protect it.
- Can't find a token leak with grep because the log is empty: make sure the
  error path actually logs `scrub_exception` and that `configure_logging` uses
  the same `Secret` object as the adapter.

## Reference

`b46af86` — full diff and commit message; the tests added there
(`test_startup.py`, `test_bridge.py` frontier/queue/stop sections,
`test_config.py` state path, `test_telegram_adapter.py`) are the reference
audit suite.
