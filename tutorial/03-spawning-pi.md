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

### Create the importable skeleton and test fixtures first

Add the new config fields and the `pi` port shapes before writing the tests.
As before, bodies stay dummy (`raise NotImplementedError`); constructors and
dataclasses only need to accept/store the arguments tests pass.

`src/sebastian_telegram/config.py`: extend `Config` with the two fields this
lesson consumes, and keep `load_config` constructible (placeholder values are
fine until you implement the parsing):

```python
@dataclass(frozen=True)
class Config:
    token: Secret
    poll_timeout: int
    api_base_url: str
    vault_dir: Path
    pi_bin: str
```

`src/sebastian_telegram/pi.py`:

```python
@dataclass(frozen=True)
class TurnResult:
    text: str
    stop_reason: str
    aborted: bool
    exit_code: int
    error_summary: str

    @classmethod
    def success(cls, text: str) -> "TurnResult":
        raise NotImplementedError

class TurnHandle(Protocol):
    pid: int
    process_group: int
    async def result(self) -> TurnResult: ...
    async def terminate(self, grace: float) -> None: ...

class Pi(Protocol):
    async def start(self, session_id: str, prompt: str) -> TurnHandle: ...

class SubprocessPi:
    def __init__(
        self,
        pi_bin: str,
        cwd: os.PathLike[str] | str,
        *,
        secret: Secret | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        ...  # accept/store arguments; no spawning yet

    async def start(self, session_id: str, prompt: str) -> TurnHandle:
        raise NotImplementedError
```

`SubprocessTurn` is the adapter's internal handle implementation; tests do not
import it directly, so you can add it when you implement `start()`. The fake
`pi` and fixture JSONL files below are test assets you create before the tests
so the subprocess tests have a deterministic external system to run against.

Build a fake `pi` executable in `tests/bin/fake_pi.py` (a small executable
Python script) driven by environment variables so tests describe one run
declaratively:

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

### Tests

Each test below names the test type, the call under test, its setup, and the
assertions:

In `tests/test_config.py` (unit/config tests calling `load_config(env=...)`):

- **Unit/config test** — `test_vault_dir_defaults_to_home_vault_and_is_configurable`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** env with `HOME=/tmp/home` and no vault override; second case
    with `SEBASTIAN_TELEGRAM_VAULT_DIR` set.
  - **Assert:** default is `/tmp/home/vault`; explicit value wins.
- **Unit/config test** — `test_pi_bin_defaults_to_pi_and_is_configurable`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** env without `SEBASTIAN_TELEGRAM_PI_BIN`; second case with it set.
  - **Assert:** default is `"pi"`; explicit value wins.

Tests in `tests/test_pi_adapter.py` (`SubprocessPi` + fake `pi` subprocess):

- **Subprocess integration test (`SubprocessPi` + fake `pi`)** —
  `test_final_text_is_the_last_assistant_message_without_thinking_or_tool_text`.
  - **Call under test:** `handle = await SubprocessPi(..., env={"FAKE_PI_FIXTURE":
    <final_text>}).start(session_id, prompt)`; `result = await handle.result()`.
  - **Setup:** fixture `final_text.jsonl`, fake `pi` exiting 0.
  - **Assert:** `result.text` is the exact final text block, with `_this_` and
    backticks intact; no thinking/tool text.
- **Subprocess integration test** —
  `test_the_text_comes_from_the_last_message_end_never_from_deltas`.
  - **Call under test:** same `start()`/`result()` flow.
  - **Setup:** fixture `delta_stream.jsonl`.
  - **Assert:** `result.text == "authoritative final text"`, not the delta.
- **Subprocess integration test** —
  `test_a_length_stop_reason_reaches_the_bridge_without_thinking_or_tool_text`.
  - **Call under test:** same `start()`/`result()` flow.
  - **Setup:** fixture `length.jsonl`.
  - **Assert:** `result.text == "partial answer"` and
    `result.stop_reason == "length"`.
- **Subprocess integration test** —
  `test_an_error_stop_reason_is_reported_even_when_pi_exits_zero`.
  - **Call under test:** same flow.
  - **Setup:** fixture `error_stop.jsonl`, `FAKE_PI_EXIT=0`.
  - **Assert:** `result.stop_reason == "error"` despite exit 0.
- **Subprocess integration test** — `test_an_aborted_run_is_reported`.
  - **Call under test:** same flow.
  - **Setup:** fixture `aborted.jsonl`.
  - **Assert:** `result.aborted is True`.
- **Subprocess integration test** — `test_a_malformed_line_does_not_stop_parsing`.
  - **Call under test:** same flow.
  - **Setup:** fixture `malformed.jsonl` with a non-JSON line between valid
    events.
  - **Assert:** `result.text == "survived"`.
- **Subprocess/argv test** —
  `test_prompt_beginning_with_a_dash_arrives_as_text_not_an_option`.
  - **Call under test:** `await SubprocessPi(...).start(session_id, "-prompt")`
    and read `FAKE_PI_RECORD` JSON.
  - **Setup:** fake `pi` recording argv; prompt begins with `-`.
  - **Assert:** recorded argv contains `--mode json -p --session-id <id>` and
    `--` followed by the prompt verbatim as the final element.
- **Subprocess/process-group test** — `test_child_runs_in_its_own_process_group`.
  - **Call under test:** `start()` against recording fake `pi`.
  - **Setup:** fake `pi` records its pid and process group.
  - **Assert:** recorded pgrp equals recorded pid and differs from the test
    process's group.
- **Subprocess/stderr test** — `test_stderr_tail_is_kept_and_scrubbed`.
  - **Call under test:** `start()`/`result()` with a secret passed to
    `SubprocessPi`.
  - **Setup:** `FAKE_PI_STDERR` containing more than the 8 000-char limit with
    the token embedded.
  - **Assert:** `result.error_summary` contains only the tail and no token.
- **Subprocess/secrets test** — `test_token_never_reaches_pi_argv_or_environment`.
  - **Call under test:** `start()` with `secret=Secret(token)` and fake `pi`
    recording argv/env.
  - **Setup:** fake `pi` record file.
  - **Assert:** neither recorded argv nor recorded environment contains the token
    value.
- **Subprocess failure test** —
  `test_missing_pi_binary_surfaces_as_a_failed_turn_not_a_hang`.
  - **Call under test:** `await SubprocessPi("/nonexistent/pi", ...).start(...)`.
  - **Setup:** `pi_bin` points at a nonexistent path.
  - **Assert:** `start()` raises `OSError` promptly (no hang).
- **Subprocess termination test (`SubprocessPi` + fake `pi`)** —
  `test_terminate_kills_the_whole_process_group`.
  - **Call under test:** `handle = await pi.start(...)`, then
    `await handle.terminate(grace=0.5)`, then `result = await handle.result()`.
  - **Setup:** fake `pi` with `FAKE_PI_SLEEP` long enough to stay alive and a
    spawned child process whose pid is written to `FAKE_PI_CHILD_PID`; wait
    for the pid file before terminating.
  - **Assert:** the child pid is dead, `result()` resolves promptly, and
    `result.aborted is True`.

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
