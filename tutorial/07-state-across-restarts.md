# L7 — State across restarts

**Depth:** D (external systems: durable state + update frontier)
**Reference:** `3c2c954` (#5), fixes in `b46af86` — `state.py`, `bridge.py`;
tests `test_state.py`, `test_bridge.py` restart section

## Why this step

The walking skeleton keeps its offset in memory. Restart the service and
Telegram re-delivers every unconfirmed update — the user gets old messages
answered again.

At the same time, "confirmed" must not mean "received": if handling an update
fails (turn failure, delivery failure), a restart must re-deliver it instead of
losing it forever. That distinction is the **frontier**. (Session names are
still the deterministic `tg-<chat_id>` in this lesson; L9 adds persisted
sessions when `/new` makes the chosen session vary.)

## Concepts

### State configuration and validation

Two new variables join `Config` in this lesson:

| Variable | Default | Meaning |
|---|---|---|
| `SEBASTIAN_TELEGRAM_STATE_DIR` | `$XDG_STATE_HOME/sebastian-telegram` (or `$HOME/.local/state/sebastian-telegram`) | Parent directory for the default state file |
| `SEBASTIAN_TELEGRAM_STATE_PATH` | `$SEBASTIAN_TELEGRAM_STATE_DIR/state.json` | Explicit state file path |

Startup validates the state location before the first message:

- `STATE_DIR` stays the **default parent** of `state.json`; an explicit
  `STATE_PATH` may live anywhere, so the directory that must be writable is
  `state_path.parent`, not necessarily `STATE_DIR`.
- Create the parent directory if needed with mode `0700`.
- Probe writability with a temp file (`tempfile.mkstemp` in that directory,
  close, unlink). A read-only directory, or a parent path that is a regular
  file, is a `ConfigError`.
- If the probe fails with `PermissionError`, fail with a clear message rather
  than waiting until the first state save.

### What state is persisted

One small JSON file (default `<STATE_DIR>/state.json`, configurable via
`SEBASTIAN_TELEGRAM_STATE_PATH`):

```json
{
  "offset": 42
}
```

- `offset`: the persisted frontier (int or null). This is the only thing that
  needs to survive a restart in this lesson. L9 adds a `sessions` mapping when
  `/new` makes the session id non-deterministic.

### Atomic writes

A crash mid-write must not corrupt the state:

1. Create parent dir mode `0700` if needed.
2. `tempfile.mkstemp(dir=path.parent, prefix=".state-", suffix=".tmp")`.
3. Write JSON (indent 2, sort_keys), `flush()`, `os.fsync(fd)`.
4. `os.chmod(tmp, 0o600)`.
5. `os.replace(tmp, path)` (atomic rename on the same filesystem).
6. Clean up the temp file if anything fails.

The state file is private (`0600`); the state directory is `0700`.
`StateStore` methods in this lesson: `load()`, `save(state)`, `offset()`,
`set_offset()`, `persist()`.

### Recovery from a bad state file

On `load()`:

- Missing file → fresh state (`offset=None`), logged
  `event=state_reinitialised reason=missing` at WARNING.
- Unreadable/corrupt (bad JSON, wrong types, truncated) → same fresh state
  with reason `unreadable`/`corrupt`. Never fatal.
- A leftover `.state-*.tmp` file from a crash is ignored.
- Validate shape: accept `offset` only if it is an int, otherwise `None`.

Bridge loads state eagerly at construction so a missing/corrupt file is logged
at startup.

### The frontier algorithm (subtle)

While running, the bridge tracks:

- `_frontier` — the persisted value.
- `_runtime_offset` — the next offset sent to `getUpdates`, always at or ahead
  of the frontier.
- `_unhandled: set[int]` — update IDs received in this process whose handling
  has not yet completed successfully.

On each batch:

1. Advance `_runtime_offset` past the **whole batch** (`update_id + 1`) before
   doing any work, and add every update id to `_unhandled`. This stops Telegram
   re-delivering work already in memory.
2. Dispatch handling.
3. When one update completes successfully: remove it from `_unhandled`, then
   set the persisted frontier to:
   - `min(_unhandled)` if anything is still unhandled, else
   - `_runtime_offset`.
   Persist only if the value changed.

If handling raises (failed turn, failed delivery, unexpected exception): log
`event=update_failed` with chat/update/scrubbed error and **leave the update in
`_unhandled`**. The frontier stays behind it, so a restart re-delivers it. The
bridge keeps handling later updates (L8 adds the per-chat queue that makes
this concurrent); the frontier does not block other work in memory.

On startup (`run()`):

- Load persisted `offset`.
- If null (first ever start): drain and discard the backlog with zero-timeout
  polls until empty, set the frontier to the max update id + 1, persist it.
  (So a fresh install answers no old messages, and a restart with state does
  not discard anything.) A failed zero-timeout poll is logged as `poll_failed`
  and the drain retries with the same runtime offset.
- Reset `_unhandled` and `_runtime_offset` to the frontier.

Subtlety: a batch's updates all get the same dispatch time, but the frontier
only advances past updates that are handled. Suppose update 10 fails and 11
succeeds: `_unhandled={10}`, so the persisted frontier is 10 even though 11 was
already answered. On restart, Telegram re-delivers 10 (the desired behaviour)
and also 11 (so 11 may be answered again). The reference deliberately chooses
"never lose 10" over "never repeat 11"; Telegram's offset is a single number,
so there is no way to confirm 11 without also confirming 10. Note this
trade-off in your own words. With one worker per chat, the common case is a
failed update with no later successful sibling, so the frontier simply sits at
that update's id.

## Write these failing tests first

In `tests/test_config.py` (state config moves here from the earlier config
lessons — they did not need it yet):

- `test_default_state_path_uses_home_and_xdg_state_home` — with only `HOME`,
  `$HOME/.local/state/sebastian-telegram/state.json`; with `XDG_STATE_HOME`,
  uses that.
- `test_explicit_state_path_wins_and_writability_is_checked_on_its_parent` —
  set `STATE_DIR` to one temp path and `STATE_PATH` to a different writable
  location; startup succeeds and uses the explicit path. Point `STATE_PATH` at
  a path whose parent is a regular file (or an unwritable directory) and assert
  `ConfigError`.
- `test_missing_state_directory_is_created_with_mode_0700`.

`tests/test_state.py`:

- `test_missing_state_file_is_a_fresh_state` — `offset() is None`.
- `test_missing_state_file_is_logged_and_starts_clean` — WARNING
  `state_reinitialised reason=missing`.
- `test_state_round_trips_offset` — save then reload in a new `StateStore`
  gives the same offset.
- `test_corrupt_state_file_is_reinitialised_not_fatal` — write `not json` (and
  valid JSON with wrong shape/truncated) → fresh state, logged reason
  `corrupt`.
- `test_a_truncated_state_file_starts_cleanly_with_a_log`.
- `test_a_leftover_half_written_temp_file_does_not_stop_startup`.
- `test_state_file_mode_is_private` — saved file is `0600`, directory `0700`.

`tests/test_bridge.py`:

- `test_handled_updates_advance_the_persisted_frontier_across_a_restart` —
  after handling updates 1–2, state offset is 3; a new bridge polls with
  offset 3 and does not discard the backlog.
- `test_a_message_left_unhandled_when_killed_is_redelivered` — simulate a turn
  held open / process killed before handling finishes; the persisted offset is
  still at/before that update; a new bridge polls from there and handles it.
- `test_a_failed_turn_leaves_its_update_unhandled_while_later_messages_run` —
  first update fails, a later update succeeds → offset does not advance past
  the failed update, while the later message is still handled and answered.
  (L8 re-tests this with the real per-chat queue.)
- `test_a_failed_delivery_is_not_retried_and_leaves_the_update_unhandled` —
  send fails once (no bridge retry), offset stays at/before the update.
- `test_unhandled_after_successful_siblings_keeps_frontier_at_the_earliest` —
  update with id X fails, later id Y succeeds → persisted frontier is X (not
  Y+1).
- `test_first_start_discards_the_pending_backlog` — no persisted state yet;
  pre-existing update is not answered; a later message is; the persisted
  offset is past the discarded batch. Flip L4's temporary test
  `test_first_start_answers_a_pre_existing_update_for_now`.
- `test_a_failed_poll_while_discarding_the_backlog_still_discards_it` — the
  first zero-timeout poll raises `TelegramError`; the drain retries and still
  ends at the right offset.

## Build it

- `config.py`: add `state_path: Path` with the validation above.
- `state.py`: `State` dataclass (`offset: int | None`), `StateStore(path,
  logger=None)` with the methods above, atomic `save`, recovery warnings via
  `log_event`. Do not add sessions or generation minting yet.
- `bridge.py`:
  - Constructor takes `state: StateStore`, calls `state.load()` eagerly.
  - Track `_frontier`, `_unhandled`, `_runtime_offset`.
  - `_next_frontier()` and `_set_frontier()` as described.
  - `_handle_update_safely(update)` wrapper: try `handle_update`; on success
    discard from unhandled and advance frontier; on exception log `update_failed`
    and leave unhandled. (Re-raise `CancelledError`.)
  - `run()` handles first-start backlog discard and persists the starting
    frontier.
- Keep the simple sequential dispatch for now; L8 replaces it with tasks and
  the scheduler while keeping this frontier logic around the new submit path.
- `main.py` (`build_service`) builds `StateStore(config.state_path,
  logger=logger)` and passes it to `Bridge`.

## Verify

### Automated

`pytest tests/test_state.py tests/test_bridge.py` green.

### Live check (real Telegram)

Run the service with a real state path. Send a message, get an answer, then
Ctrl-C and restart. Check `state.json`: offset advanced past the update, mode
`600`; after restart, no old message is re-answered. Send a new message and
confirm it is answered.

Corrupt the state intentionally (`echo garbage > state.json`) and start again:
logs show `state_reinitialised reason=corrupt`, the service runs, and on this
restart the backlog is drained and discarded (fresh state means first start).

## If you get stuck

- `os.replace` fails across filesystems: `mkstemp` must use the state file's own
  parent directory, not the system temp dir.
- Frontier test flakiness: await the send/answer before asserting the state
  file, and remember `handle_update` completion only triggers persist.
- Writing state on every update is fine at this scale; don't over-engineer
  batching.

## Reference

`3c2c954` — `src/sebastian_telegram/{state,bridge}.py`,
`tests/{test_state,test_bridge}.py`, `tests/fakes.py`. `b46af86` fixes failure
propagation to the frontier and state path handling.
