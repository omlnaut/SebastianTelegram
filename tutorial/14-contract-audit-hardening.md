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

### Confirm the test structure first

This is an audit lesson: no new production classes or signatures are
introduced. Before writing the tests, confirm the structures they bind to are
in place from earlier lessons:

- Production names/signatures already imported by tests: `load_config`,
  `ConfigError`, `serve(env)`, `cli()`, `build_service`, `Bridge.run()`,
  `Scheduler.submit`/`submit_new`/`stop`/`status`, `StateStore` methods,
  `BotApiClient` (with retry constructor options), `Update`, `TurnResult`,
  `parse_command`, `status_line`, `frame_prompt`, plus the pure delivery helpers
  from L5 (`answer_filename`, `failure_notice`, `truncation_warning`).
- Test doubles already in `tests/fakes.py`: `FakeTelegram` (`sent`,
  `documents`, `reactions`, `offsets`, `fail_polls`, `fail_sends`,
  `send_started`, `send_gate`), `FakePi` (`started`, `hold`/`release`,
  `max_active_by_session`, `fail_next`), `FakeClock` (`wall`, `mono`),
  `RecordingSleeper`, and the `update(...)` helper. L12 adds `FakeBotApi` +
  `service_env`; L13 adds `tests/unitfile.py`.
- If a test needs a failure that a fake does not expose (for example a
  `StateStore.start_new_session` that raises, or a send gate in flight), add a
  test-local fake/monkeypatch rather than a new production placeholder.
- Keep the seam explicit in each test: pure helper unit test, HTTP-boundary
  `BotApiClient` + `MockTransport`, port-level `Bridge`/`Scheduler` + fakes,
  real-process `python -m sebastian_telegram` (L12), or static file/config test.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

### Config and startup seam

- **Unit/config test** —
  `test_explicit_state_path_outside_state_dir_is_probed_on_its_own_parent`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** `STATE_DIR` writable; `STATE_PATH` whose parent is a regular
    file; second case makes that parent writable.
  - **Assert:** first raises `ConfigError` mentioning the path; second succeeds
    and uses the explicit path.
- **Startup seam test (`serve`)** —
  `test_serve_fails_before_any_poll_on_each_misconfiguration`.
  - **Call under test:** `await serve(env)`.
  - **Setup:** parameterise missing token file, loose token mode (0644),
    invalid allowlist, unwritable state path; instrument/replace the Bot API
    endpoint so any `get_updates` call is observable.
  - **Assert:** each raises `ConfigError` before any `get_updates` is called.
- **CLI boundary test (`cli`)** —
  `test_cli_exits_one_without_traceback_on_config_error`.
  - **Call under test:** `cli()` with bad env / `ConfigError` path.
  - **Setup:** capture stderr.
  - **Assert:** exits code 1, stderr starts `sebastian-telegram:`, no
    `Traceback`.
- **Startup/config regression test (`load_config`)** —
  `test_shipped_env_file_boots_a_valid_configuration` (if you did L13).
  - **Call under test:** `load_config(env=...)` with values read from the
    shipped env file.
  - **Setup:** substitute `HOME` to `tmp_path`, create token file mode `600`.
  - **Assert:** still returns a valid `Config` after any config changes.

### Retry ownership and protocol

- **Bridge integration/logging test** —
  `test_bridge_does_no_retry_of_its_own_when_polling_fails`.
  - **Call under test:** `Bridge.run()` with `FakeTelegram.fail_polls`
    configured to raise `TelegramError` on each poll.
  - **Setup:** capturing logger; later queue a successful poll. Optionally use
    `RecordingSleeper` in the adapter for a separate adapter test.
  - **Assert:** each `FakeTelegram.get_updates` call corresponds to one loop
    iteration (no bridge sleep/retry), one `poll_failed` per terminal poll, and
    a later successful poll works; adapter retry delays come only from the
    adapter.
- **HTTP-boundary request test** — `test_get_updates_never_sends_allowed_updates`.
  - **Call under test:** `BotApiClient.get_updates(...)` (and any other method
    you want to pin) via `MockTransport` or L12's `FakeBotApi`.
  - **Setup:** recording handler/server that captures every request body.
  - **Assert:** no request body ever contains `allowed_updates`.
- **HTTP-boundary retry test** —
  `test_a_429_retry_after_is_not_multiplied_by_a_bridge_retry`.
  - **Call under test:** `BotApiClient.send_message(...)`/`get_updates(...)`
    with 429 then success, plus a bridge loop around it if exercising ownership.
  - **Setup:** scripted 429 response with `retry_after`, then success; recorder.
  - **Assert:** exactly two server requests and one wait, not a storm.
- **Bridge + HTTP/adapter test** —
  `test_a_failed_delivery_does_not_retry_send_message_and_leaves_update_unhandled`.
  - **Call under test:** `Bridge.run()` with `FakeTelegram.fail_sends` raising
    an ambiguous transport error (or adapter + `FakeBotApi` scripted ambiguous
    response).
  - **Setup:** real `StateStore` on `tmp_path`; one update; server/fake records
    send attempts.
  - **Assert:** server saw one request (no duplicate), and the update remains
    unhandled at the persisted frontier.
- **Bridge integration/backlog test** —
  `test_poll_failure_during_backlog_drain_retries_drain_not_service_loop`.
  - **Call under test:** `Bridge.run()` on first start with
    `FakeTelegram.fail_polls` failing once.
  - **Setup:** first zero-timeout poll raises, second returns a backlog batch,
    then a serving poll.
  - **Assert:** drain retries, discards the backlog, and the first serving poll
    uses the resulting offset.

### Frontier, queue and failure propagation

- **Bridge integration/queue test** —
  `test_a_failed_queued_turn_does_not_look_handled_and_the_queue_drains`.
  - **Call under test:** `Bridge.run()` with message A failing and message B
    queued behind A.
  - **Setup:** `FakePi` first result fails; second succeeds; real state path.
  - **Assert:** B still runs and is answered; persisted frontier stays at/before
    A's update id.
- **Bridge integration/cross-chat frontier test** —
  `test_a_failed_marker_or_turn_still_advances_other_chats`.
  - **Call under test:** `Bridge.run()` with chat 7 update failing and chat 8
    update succeeding.
  - **Setup:** two allowlisted chats; first result fails, second succeeds.
  - **Assert:** frontier is `min(unhandled)`; chat 8's answer is delivered.
- **Bridge integration/restart frontier test** —
  `test_two_chats_with_out_of_order_failures_keep_earliest_frontier`.
  - **Call under test:** `Bridge.run()` with update 10 failing and update 11
    succeeding, then a restart on the same state path.
  - **Setup:** two chats/updates; real `StateStore`.
  - **Assert:** persisted offset is 10; after restart 10 is re-delivered and 11
    may be answered again (assert the deliberate trade-off, not a surprise
    duplicate).
- **Scheduler/bridge enqueue test** —
  `test_a_worker_failure_does_not_wedge_or_strand_the_next_enqueue`.
  - **Call under test:** `Scheduler.submit`/`Bridge.run()` with rapid enqueues
    while the first turn fails.
  - **Setup:** failing first `run_message`/`FakePi` result; several immediately
    queued items.
  - **Assert:** every item is either handled or left unhandled; none is
    silently dropped; queue keeps draining.
- **Bridge integration/scrubbing test** —
  `test_failure_notice_is_scrubbed_even_when_stderr_contains_the_token`.
  - **Call under test:** `Bridge.run()` with a failed `TurnResult` whose
    `error_summary` contains the configured token.
  - **Setup:** `Config.token = Secret(token)`; failing `FakePi` result.
  - **Assert:** failure notice and logs contain no token.

### `/stop` races and completion

- **Bridge integration/race test** —
  `test_stop_after_result_is_in_hand_but_before_delivery_finishes_keeps_the_answer`.
  - **Call under test:** `Bridge.run()` with `FakeTelegram.send_gate` holding
    delivery after the turn result resolves, then `/stop`.
  - **Setup:** gate `sendMessage`; wait for `send_started`; send `/stop`;
    release gate.
  - **Assert:** answer is delivered, `/stop` replies `nothing is running`, and
    `terminate()` was not called. (Re-check the ordering of
    `turn.completed = True` and the `stop_requested` branch.)
- **Bridge integration/race tests** —
  `test_stop_before_spawn_attaches_terminates_when_spawn_resolves` and
  `test_stop_after_failed_spawn_settles_without_waiting_forever`.
  - **Call under test:** `Bridge.run()` with gates around `FakePi.start` and
    `FakePi.fail_next` (`OSError`).
  - **Setup:** spawn blocked on an event or configured to fail; send `/stop`
    before spawn settles.
  - **Assert:** successful spawn terminates the attached handle; failed spawn
    settles without waiting forever.
- **Bridge integration/queue test** —
  `test_stop_keeps_the_queue_and_only_its_own_chat`.
  - **Call under test:** `Bridge.run()` with chat 7 running, chat 8 `/stop`,
    and a queued correction in chat 7.
  - **Setup:** held turn, queued message, cross-chat stop; release/gather.
  - **Assert:** queue survives for chat 7 and chat 8's stop only affects chat 8.

### Reactions and command edge cases

- **Bridge integration/reaction test** —
  `test_queued_reactions_are_ordered_hourglass_then_eyes_for_every_item`.
  - **Call under test:** `Bridge.run()` with two messages queued behind a held
    turn, then release.
  - **Setup:** `FakeTelegram.set_reaction` yields as in L8; inspect
    `FakeTelegram.reactions` for each message.
  - **Assert:** each queued message's sequence has ⏳ before 👀, not just the
    first.
- **Bridge integration/reaction test** — `test_a_failed_reaction_never_prevents_the_answer`.
  - **Call under test:** `Bridge.run()` with `FakeTelegram.reaction_error`.
  - **Setup:** parameterise failure on the enqueue reaction and on the pickup
    reaction.
  - **Assert:** the message is still answered in both cases; failure is logged.
- **Bridge integration/filter test** — `test_unknown_chats_cannot_use_new_stop_or_status`.
  - **Call under test:** `Bridge.run()` for each command from a non-allowlisted
    chat.
  - **Setup:** parameterise `/new`, `/stop`, `/status`; allowlist excludes the
    chat.
  - **Assert:** no send, no state change, no pi start.
- **Unit/parser test** — `test_parse_command_handles_bot_suffix_case_and_whitespace`.
  - **Call under test:** `parse_command(text)` directly.
  - **Setup:** `"/new"`, `"/new@bot"`, `"/NEW"`, `"/new extra"`, leading
    whitespace.
  - **Assert:** pin each result and document what is forwarded to pi (for
    example `"/NEW"` is returned as `"NEW"` and forwarded verbatim because
    bridge comparison is lowercase exact).

### Secret and state audit

- **Real-process/artefact audit test** — `test_token_absent_from_every_artefact`.
  - **Call under test:** run L12's real-process restart scenario (or reuse its
    temp log/state/fake-pi record).
  - **Setup:** known token in token file; inspect log, fake-pi recorded argv and
    environment, `repr(config)`, state file, and shipped env file.
  - **Assert:** token value appears in none of them; state file mode `600`.
- **Bridge integration/restart recovery test** —
  `test_corrupt_or_missing_state_at_restart_reinitialises_and_does_not_crash`.
  - **Call under test:** `Bridge.run()` or real service restart with garbage
    state file.
  - **Setup:** write `not json`/garbage to state path; start service with a
    pre-existing backlog.
  - **Assert:** logs `state_reinitialised`, service runs, and fresh start drains
    backlog rather than answering old messages.
- **Bridge integration/status test** —
  `test_a_finished_turn_is_never_reported_as_running`.
  - **Call under test:** `Bridge.run()` with one quick turn, then `/status`;
    optionally also inspect `/status` while delivery is in flight using
    `send_gate`.
  - **Setup:** wait until answer delivered before status; for the in-flight
    case gate delivery and query status.
  - **Assert:** after delivery `/status` says idle; while delivery is in flight,
    document your chosen status semantics and test consistently with `/stop`'s
    rule.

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
