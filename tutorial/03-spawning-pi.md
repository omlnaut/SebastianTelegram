# L3 — Spawning `pi` and reading its stream

**Depth:** D (external systems: `pi` CLI, subprocesses, signals)
**Reference:** `fe8708f`, `e78471b` — `pi.py`; tests `test_pi_adapter.py`,
`tests/bin/fake_pi.py`, `tests/fixtures/*.jsonl`

## Why this step

The settled process model is **one `pi` subprocess per turn**:

```text
pi --mode json -p --session-id tg-<chat_id> -- <prompt>
```

with `cwd=~/vault`. The session file is the state carrier: a session survives
the process, a reboot and a bot restart. A session-scoped `pi` process cannot
be redirected mid-run in a second process (no lock exists; two concurrent `pi`
runs on one session id forked the transcript into two leaves). That makes
serialisation per chat mandatory — the next lessons handle scheduling — but
first you need one turn to run and be readable.

## Before coding: explore the `pi` CLI by hand

Run one turn in a terminal (or a notebook cell) from `~/vault` before writing
the adapter. The command is the contract you are about to wrap:

```bash
cd ~/vault
pi --mode json -p --session-id tg-playground -- "Reply with the word ok."
```

Read the raw JSONL on stdout line by line. A turn ends with an assistant
`message_end` whose `content` contains `thinking`, `text` and possibly
`toolCall` blocks, and usually a final `agent_settled` event. You will also
see intermediate `message_end` events with `stopReason: "toolUse"`; only the
**last** assistant `message_end` is the answer.

Try the following before implementing anything:

- Pipe the output through a JSONL viewer or a small Python loop and print each
  event's `type`, `message.stopReason`, and content block types. Confirm that
  `text_delta`/`message_update` events are not the authoritative answer.
- Run the same `--session-id` again and ask `What did I just ask?` to see that
  the session survives the process and is scoped to `~/vault`.
- Run a prompt starting with `-` with and without the `--` separator to see
  why the separator is required.
- Check `pi --help` for the flags on your installed version, and confirm the
  process's exit code when the prompt succeeds or fails.
- Run a prompt that takes a while and inspect how tool output appears; later
  lessons need to keep reading stdout and stderr while the process runs.

A minimal Python inspection snippet for a saved output file:

```python
import json, pathlib
for line in pathlib.Path("turn.jsonl").read_text().splitlines():
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        continue
    print(event.get("type"), event.get("message", {}).get("stopReason"))
```

## Concepts

### The `pi` CLI contract

- `-p` (print mode) runs one prompt and exits.
- `--mode json` streams JSONL events on stdout instead of only final text.
- `--session-id <id>` reuses a session or creates it if missing. Sessions are
  scoped to `cwd`, so the bridge must spawn from `~/vault` (`--session-id`
  does not carry the vault path).
- `--` terminates options, so a prompt beginning with `-` is text, not a flag.
- stdin is `DEVNULL`; argv carries no token and the child environment must not
  carry it either (inherit `os.environ`, never inject the token).

### Reading the event stream

Stdout is JSONL. The events that matter:

- `{"type": "message_end", "message": {"role": "assistant",
  "content": [{"type": "text", "text": "..."}, {"type": "thinking", ...},
  {"type": "toolCall", ...}], "stopReason": "stop"}}`

  Only the **last assistant `message_end`** is the answer. Earlier ones are
  tool-use intermediate turns (`stopReason: "toolUse"`). Concatenate the
  `type == "text"` blocks; drop `thinking` and `toolCall`. Never use
  `text_delta`/`message_update` deltas: they are not authoritative.
- `{"type": "agent_settled", "aborted": false}` — records an agent-reported
  abort.
- Lines can be malformed or non-JSON; skip them without stopping the parse.
- `stopReason` matters: `stop` (normal), `length` (truncated), `error`,
  `aborted`, `toolUse`, `pending`.

### Process control for a turn

- `asyncio.create_subprocess_exec(*argv, cwd=..., env=..., stdin=DEVNULL,
  stdout=PIPE, stderr=PIPE, start_new_session=True)`. `start_new_session=True`
  puts the child and any tool subprocesses it spawns in their own process
  group; the group id equals the child's pid.
- **Drain both pipes continuously.** If you only read stdout, a chatty stderr
  can fill the pipe buffer and deadlock the child. The reference reads stdout
  line by line and stderr in chunks in separate tasks.
- Keep only the **tail** of stderr (reference: last 8 000 characters) and
  scrub the token out of it. That tail becomes the failure notice text. That
  is the only scrubbing here: the final answer text is the model's content
  and is delivered unmodified (scrubbing it would corrupt legitimate output).
- **Termination**: signal the whole process group, not just the child —
  `os.killpg(process_group, signal.SIGTERM)`, wait up to a grace (5 s in the
  scheduler), then `os.killpg(process_group, signal.SIGKILL)` and reap. A tool
  subprocess can outlive `pi` if you only signal the direct child.
  Ignore `ProcessLookupError` when the group is already gone.
- If spawning fails (`OSError`, e.g. missing binary), that is a failed turn,
  not a hang. The port should surface it so the scheduler doesn't wait forever.

### The port

```python
@dataclass(frozen=True)
class TurnResult:
    text: str
    stop_reason: str
    aborted: bool
    exit_code: int
    error_summary: str

class TurnHandle(Protocol):
    pid: int
    process_group: int
    async def result(self) -> TurnResult: ...
    async def terminate(self, grace: float) -> None: ...

class Pi(Protocol):
    async def start(self, session_id: str, prompt: str) -> TurnHandle: ...
```

`TurnResult.success(text)` is a convenience constructor for a normal
successful turn (`stop_reason="stop"`, `aborted=False`, `exit_code=0`,
`error_summary=""`) — the default result in fakes and tests.

`SubprocessPi` takes `pi_bin`, `cwd`, optional `secret` and optional extra env
(map merged over `os.environ`; this is how tests inject `FAKE_PI_*`). `start`
returns immediately with a handle; `result()` resolves once the process exits
and both pipe readers finish. `result()` awaits a shared future under
`asyncio.shield`: several callers can await the same result, and cancelling
one waiter (or a `wait_for` timeout) must not cancel the result computation
for the others. `terminate()` is a no-op if the process has already exited.

`aborted` in the result is true when `terminate()` was called, or the agent
reported `aborted`, or `stopReason == "aborted"`. A terminated run with no
stop reason reports `stop_reason = "aborted"`.

## Write these failing tests first

Build a fake `pi` executable in `tests/bin/fake_pi.py` (a small Python script)
driven by environment variables so tests describe one run declaratively:

- record argv, environment, pid and process group to a JSON file
  (`FAKE_PI_RECORD`);
- stream a fixture JSONL file to stdout (`FAKE_PI_FIXTURE`);
- write stderr (`FAKE_PI_STDERR`);
- optionally spawn a long-lived child process and record its pid
  (`FAKE_PI_CHILD_PID`) to prove group termination;
- sleep (`FAKE_PI_SLEEP`) and exit with a chosen code (`FAKE_PI_EXIT`).

Fixtures in `tests/fixtures/`:

- `final_text.jsonl` — session/start/tool-use turn, then a final assistant
  message with thinking + text + toolCall, `stopReason=stop`; includes a stale
  earlier assistant message and a text delta. Expected answer: only the final
  text block, with `_this_` and backticks intact.
- `delta_stream.jsonl` — a `text_delta` that must NOT win over `message_end`.
- `error_stop.jsonl` — `stopReason=error` with exit 0.
- `aborted.jsonl` — `stopReason=aborted` + `agent_settled.true`.
- `length.jsonl` — `stopReason=length` with thinking/text/toolCall.
- `malformed.jsonl` — a non-JSON line between valid events.

Tests in `tests/test_config.py`:

- `test_vault_dir_defaults_to_home_vault_and_is_configurable` — with
  `HOME=/tmp/home`, default is `/tmp/home/vault`; explicit
  `SEBASTIAN_TELEGRAM_VAULT_DIR` wins.
- `test_pi_bin_defaults_to_pi_and_is_configurable`.

Tests (`tests/test_pi_adapter.py`):

- `test_final_text_is_the_last_assistant_message_without_thinking_or_tool_text`
  — fixture `final_text` yields the exact final text.
- `test_the_text_comes_from_the_last_message_end_never_from_deltas` — fixture
  `delta_stream` yields `"authoritative final text"`, not the delta.
- `test_a_length_stop_reason_reaches_the_bridge_without_thinking_or_tool_text`
  — fixture `length` yields `"partial answer"`, `stop_reason == "length"`.
- `test_an_error_stop_reason_is_reported_even_when_pi_exits_zero` — fixture
  `error_stop`, exit 0, `stop_reason == "error"`.
- `test_an_aborted_run_is_reported` — fixture `aborted` gives `aborted is True`.
- `test_a_malformed_line_does_not_stop_parsing` — fixture `malformed` yields
  `"survived"`.
- `test_prompt_beginning_with_a_dash_arrives_as_text_not_an_option` — record
  file argv contains `--`, then the prompt verbatim; also assert argv has
  `--mode json -p --session-id <id>`.
- `test_child_runs_in_its_own_process_group` — recorded pgrp equals recorded
  pid (and differs from the test process's group).
- `test_stderr_tail_is_kept_and_scrubbed` — feed stderr longer than the limit
  with the token embedded; result's `error_summary` holds only the tail and no
  token.
- `test_token_never_reaches_pi_argv_or_environment` — pass a secret; neither
  recorded argv nor env contains its value.
- `test_missing_pi_binary_surfaces_as_a_failed_turn_not_a_hang` — point
  `pi_bin` at a nonexistent path; `start()` raises `OSError` (do not hang).
- `test_terminate_kills_the_whole_process_group` — long sleep + child process;
  call `terminate(grace=0.5)`; assert child pid is dead, `result()` resolves
  promptly, `aborted` true.

## Build it

- Extend `Config` with the two values this lesson needs:
  - `SEBASTIAN_TELEGRAM_VAULT_DIR`, default `~/vault` (relative to `HOME`);
  - `SEBASTIAN_TELEGRAM_PI_BIN`, default `pi`.
  Add tests in `tests/test_config.py` for their defaults and overrides. This is
  the incremental config rule from L2: a field arrives with the feature that
  consumes it.
- `pi.py`: `TurnResult` (with the `success(text)` helper), `TurnHandle`, `Pi`,
  `SubprocessPi`, `SubprocessTurn`.
- `SubprocessTurn` owns three tasks: stdout reader, stderr reader, waiter.
  The waiter awaits process exit, then both readers, then resolves one future.
  `result()` awaits that future under `asyncio.shield` so a caller cannot
  cancel the shared result for other waiters.
- Do not scrub the final answer text; only stderr is scrubbed. The answer can
  legitimately contain anything the model wrote.
- `terminate()` must be idempotent and safe after exit.

### Syntax reminders

```python
process = await asyncio.create_subprocess_exec(
    *argv, cwd=cwd, env=env,
    stdin=asyncio.subprocess.DEVNULL,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
    start_new_session=True,
)
os.killpg(process.pid, signal.SIGTERM)
```

## Verify

### Automated

`pytest tests/test_pi_adapter.py` green.

### Live check with real `pi`

From `~/vault`, run manually:

```bash
cd ~/vault
pi --mode json -p --session-id tg-manual -- "Reply with the word ok."
```

Observe the JSONL events: identify `message_end` for the assistant, its
`content` blocks, `stopReason`, and `agent_settled`. Run it a second time with
the same `--session-id` and ask "What did I just ask?" to see the session
continue. Then run your `SubprocessPi` against real `pi` in a short scratch
script and print the `TurnResult`.

## If you get stuck

- Deadlock during large output: you are not reading stderr while awaiting
  stdout (or vice versa).
- `result()` hangs after kill: the waiter is awaiting pipe readers that never
  saw EOF because a grandchild inherited the pipes. Killing the process group
  fixes this.
- Grandchild check race: wait until the child pid file exists before calling
  `terminate`.
- The `text_delta` fixture trap: if you parse `message_update`, you will get
  the stale string; the correct source is the last assistant `message_end`.

## Reference

`fe8708f` — `src/sebastian_telegram/pi.py`,
`tests/test_pi_adapter.py`, `tests/bin/fake_pi.py`, `tests/fixtures/`.
`e78471b` adds the `length` fixture and delta-stream test.
