# L5 — Delivery and failure semantics

**Depth:** D (behavioural design)
**Reference:** `e78471b` (#4) — `bridge.py`; tests `test_bridge.py` delivery
section, `test_pi_adapter.py` length tests; fixtures `length.jsonl`,
`delta_stream.jsonl`

## Why this step

The walking skeleton posts `result.text` or a generic notice. That is
dishonest in four ways:

1. Telegram rejects messages over 4 096 characters. A long answer must arrive
   intact, not truncated or errored.
2. `pi` can hit the model's output limit (`stopReason=length`) and still exit 0:
   the text is real but incomplete. Passing it off as final lies to the user.
3. `pi` can stop with `stopReason=error` or `aborted` *while exiting 0*. The
   exit code alone is not the success signal.
4. A failed turn should tell the user something useful (exit code, stop reason,
   stderr tail) without leaking the token, and must not post partial output as
   if it were an answer.

## Concepts

### One delivery rule: message or document

- Threshold: 3 500 characters (plain Telegram limit is 4 096; the decision
  picked 3 500 for headroom).
- `<= 3 500`: `sendMessage` plain text, `reply_to=update.message_id`.
- `> 3 500`: `sendDocument` (add it to the `Telegram` Protocol and
  `BotApiClient` in this lesson) with:
  - bytes = the answer encoded as **exact UTF-8** (no truncation, no added
    newline, no Markdown conversion);
  - filename `tg-<chat_id>-<UTC timestamp>.md`, stamp formatted
    `YYYYMMDDTHHMMSSZ` from the injected wall clock;
  - content type `text/markdown`;
  - `reply_to=update.message_id`, no caption.

### Wall clock as a port

Generating a filename from the current time is the first place the bridge needs
the wall clock. Inject it as a port so tests can pin the timestamp instead of
matching `datetime.now()`:

```python
class Clock(Protocol):
    def now(self) -> float: ...

class SystemClock:
    def now(self) -> float:
        return time.time()
```

`answer_filename(chat_id, completed_at)` takes `completed_at = clock.now()` (wall
time in seconds) when the answer is prepared, converts it with `timezone.utc`,
and formats it `%Y%m%dT%H%M%SZ`. `Bridge` takes the `clock` port;
`build_service` defaults it to `SystemClock()` and lets tests inject a fake.
- The threshold decides by character count (`len(text)`), including a truncated
  answer with its warning appended.

### Success or failure?

Define one predicate over `TurnResult`:

```text
failed = result.aborted
      or result.exit_code != 0
      or result.stop_reason in {"error", "aborted", "none"}
```

`"none"` means no final assistant `message_end` gave a stop reason — treat it
as a failure, not success. `"stop"` is the only normal success. `"length"` is
its own branch. `"toolUse"` / `"pending"` should not be the final assistant
message's reason; if they somehow are, the predicate still decides.

### The three non-success branches

- **Failure** (`failed`):
  - Withhold `result.text` entirely (even partial or aborted output).
  - Answer = failure notice: `turn failed (exit <code>[, <stop_reason>]): <tail>`
    where `stop_reason` is included only when present and not `none`; the tail
    is `error_summary` whitespace-collapsed and cut to 300 characters with
    `...`. Scrub the whole notice against the token as well.
  - Log `event=turn_failed` with chat/update/session/exit/stop/scrubbed stderr.
  - Notice is still delivered through the same 3 500 threshold rule.
- **Spawn failure**: if `start()` itself raises `OSError`, there is no
  `TurnResult`; log `turn_spawn_failed` and post the scrubbed notice
  `turn failed to start: <error>` instead.
- **`stopReason=length`** (and not otherwise failed):
  - `partial = result.text.rstrip()`.
  - Warning: `⚠️ output truncated: the assistant hit the length limit, so this
    answer is incomplete.`
  - Answer = `partial + "\n\n" + warning` if partial, else warning alone.
  - Delivered normally; a long truncated answer becomes a document carrying
    both partial text and warning.
  - Log `turn_done` with `truncated=true`.
- **Empty success**:
  - `result.text` is blank → answer `(no output)`.
  - Log `turn_done` with `chars=len(answer)`.

### Why plain text, not Telegram Markdown

Telegram's legacy Markdown is not CommonMark and its HTML mode requires
escaping every `<`, `>`, `&`. The decision is plain text (no `parse_mode`), so
`_underscores_`, backticks and asterisks arrive exactly as written. Documents
are `.md` only as a filename/type; their bytes are the model's text untouched.

## Write these failing tests first

### Create the importable skeleton and fakes first

Add the clock port, the delivery helper names, and the document method shape
before writing the tests. Keep bodies dummy (`raise NotImplementedError`).

`src/sebastian_telegram/clock.py`:

```python
class Clock(Protocol):
    def now(self) -> float: ...

class SystemClock:
    def now(self) -> float:
        raise NotImplementedError
```

`src/sebastian_telegram/bridge.py`: extend `Bridge.__init__` with the clock port
and expose the pure helpers the lesson's “Build it” section names:

```python
_MAX_MESSAGE_CHARS = 3500
_FAILED_STOP_REASONS = frozenset({"error", "aborted", "none"})
_NOTICE_TAIL_LIMIT = 300

def answer_filename(chat_id: int, completed_at: float) -> str:
    raise NotImplementedError

def failure_notice(result: TurnResult) -> str:
    raise NotImplementedError

def truncation_warning(stop_reason: str) -> str:
    raise NotImplementedError

def _failed(result: TurnResult) -> bool:
    raise NotImplementedError

class Bridge:
    def __init__(
        self,
        config: Config,
        telegram: Telegram,
        pi: Pi,
        clock: Clock,
        logger: logging.Logger,
    ) -> None:
        ...
```

`src/sebastian_telegram/main.py`: extend the composition helper with the clock
override:

```python
def build_service(
    config: Config,
    logger: logging.Logger,
    *,
    telegram: Telegram | None = None,
    pi: Pi | None = None,
    clock: Clock | None = None,
) -> Bridge:
    raise NotImplementedError
```

`src/sebastian_telegram/telegram.py`: add `send_document` to both the
`Telegram` Protocol and `BotApiClient`:

```python
async def send_document(
    self,
    chat_id: int,
    filename: str,
    data: bytes,
    reply_to: int | None = None,
) -> None: ...
```

The private `_call` parameters for form/files data are implementation details;
no test imports `_call` directly.

Extend the test doubles in `tests/fakes.py` before the tests:

- `FakeClock` — `now()` returns a fixed wall value that tests choose (e.g. a
  `wall` attribute), so filename assertions are deterministic.
- `FakeTelegram` — add `documents` records with fields `chat_id`, `filename`,
  `data`, `content_type`, and `reply_to`, filled by `send_document(...)`.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

In `tests/test_bridge.py` (bridge integration tests: real `Bridge` + in-memory
`FakeTelegram`/`FakePi`/`FakeClock`, no HTTP/subprocess):

- **Bridge integration test** —
  `test_a_3_000_character_answer_arrives_as_a_message_not_a_file`.
  - **Call under test:** run `Bridge.run()` with one allowlisted update whose
    `FakePi` result is a 3 000-character string.
  - **Setup:** `FakePi` returns `TurnResult.success("x" * 3000)`;
    `FakeClock` fixed.
  - **Assert:** exactly one `FakeTelegram.sent` message containing the text;
    `FakeTelegram.documents` is empty.
- **Bridge integration test** —
  `test_the_3_500_character_threshold_decides_message_or_document`.
  - **Call under test:** run `Bridge.run()` once per boundary length.
  - **Setup:** parameterise answer lengths 3 500 and 3 501; `FakeClock` fixed.
  - **Assert:** 3 500 → one `send_message`, no document; 3 501 → one
    `send_document`, no message.
- **Bridge integration test** —
  `test_a_long_answer_arrives_as_a_markdown_document_with_no_truncated_bytes`.
  - **Call under test:** run `Bridge.run()` with a ~6 000-character answer of
    varied Unicode.
  - **Setup:** fixed `FakeClock.wall`; answer text in `TurnResult.success`.
  - **Assert:** one document with `filename` matching
    `tg-7-<UTC stamp>.md`, `data == text.encode("utf-8")` exactly,
    `content_type == "text/markdown"`, `reply_to` the update's message id, and
    no `send_message`.
- **Bridge integration test** —
  `test_a_length_stop_reason_posts_the_partial_text_with_a_truncation_warning`.
  - **Call under test:** run `Bridge.run()` with result
    `TurnResult("partial answer", "length", False, 0, "")`.
  - **Setup:** one allowlisted update; logger capturing events.
  - **Assert:** message equals
    `"partial answer\n\n⚠️ output truncated: the assistant hit the length limit, so this answer is incomplete."`;
    log `turn_done` has `truncated=true`.
- **Bridge integration test** —
  `test_a_long_length_truncated_answer_arrives_as_a_document_carrying_the_warning`.
  - **Call under test:** run `Bridge.run()` with a >3 500-character partial
    and `stop_reason="length"`.
  - **Setup:** fixed clock; long partial result.
  - **Assert:** one document whose bytes contain both the partial text and the
    truncation warning.
- **Bridge integration test** —
  `test_an_error_stop_reason_is_a_failure_even_though_pi_exits_zero`.
  - **Call under test:** run `Bridge.run()` with result
    `TurnResult("partial out", "error", False, 0, "provider blew up")`.
  - **Setup:** one allowlisted update.
  - **Assert:** sent notice contains
    `turn failed (exit 0, error): provider blew up` and does **not** contain
    `partial out`.
- **Bridge integration test** —
  `test_an_aborted_response_withholds_partial_output_and_posts_a_notice`.
  - **Call under test:** run `Bridge.run()` with an aborted result carrying
    text.
  - **Setup:** `TurnResult("partial", "aborted", True, 0, "")`.
  - **Assert:** notice only; the partial text is absent from all sends.
- **Bridge integration test** —
  `test_a_non_zero_exit_withholds_partial_output_even_with_a_stop_reason`.
  - **Call under test:** run `Bridge.run()` with `exit_code=1` and
    `stop_reason="error"`.
  - **Setup:** result with partial text.
  - **Assert:** notice only; notice includes exit 1; no partial text sent.
- **Bridge integration test** —
  `test_a_failed_turn_posts_a_notice_and_the_next_message_still_runs` (from L4,
  now with exact notice shape).
  - **Call under test:** run `Bridge.run()` with a failing then succeeding
    message.
  - **Setup:** first `FakePi` result is a failed `TurnResult`, second succeeds.
  - **Assert:** first gets the exact failure notice; second is still answered.
- **Bridge integration/notice test** —
  `test_the_failure_notice_tail_is_bounded_and_scrubbed`.
  - **Call under test:** run `Bridge.run()` with a failed result whose
    `error_summary` is long and contains the configured token.
  - **Setup:** `Config.token` is a `Secret(token)`; `error_summary` includes
    repeated token text.
  - **Assert:** sent notice's tail is bounded to ≤300 chars with `...` when cut,
    and the token does not appear.

In `tests/test_pi_adapter.py` (subprocess integration tests already built in
L3; keep them green):

- **Subprocess integration test** —
  `test_a_length_stop_reason_reaches_the_bridge_without_thinking_or_tool_text`.
  - **Call under test:** `handle.result()` from `SubprocessPi.start()`.
  - **Setup:** `length.jsonl` fixture.
  - **Assert:** text `"partial answer"`, `stop_reason == "length"`.
- **Subprocess integration test** —
  `test_the_text_comes_from_the_last_message_end_never_from_deltas`.
  - **Call under test:** same flow.
  - **Setup:** `delta_stream.jsonl`.
  - **Assert:** authoritative final text, never the delta text.

In `tests/test_telegram_adapter.py` (HTTP-boundary `BotApiClient` +
`MockTransport` tests):

- **HTTP-boundary request test** — `test_send_message_carries_no_parse_mode`.
  - **Call under test:** `await client.send_message(chat_id=..., text=...,
    reply_to=...)`.
  - **Setup:** recording `MockTransport` returning an `ok: true` payload.
  - **Assert:** recorded JSON body has exactly `chat_id`, `text` and optional
    `reply_to_message_id`; no `parse_mode`.
- **HTTP-boundary multipart request test** —
  `test_send_document_uploads_the_exact_bytes`.
  - **Call under test:** `await client.send_document(chat_id=..., filename=...,
    data=b"...", reply_to=...)`.
  - **Setup:** recording `MockTransport` returning `ok: true`.
  - **Assert:** request is multipart; form fields `chat_id` and optional
    `reply_to_message_id`; `document` part has the filename, exact bytes and
    content type `text/markdown`. (`httpx` sends multipart when you pass
    `files={"document": (filename, data, "text/markdown")}` alongside
    `data=form`.)

## Build it

Add `clock.py` with the `Clock` Protocol (`now()`) and `SystemClock` (`time.time()`).
Update `Bridge` to take `clock`, and `build_service` to inject `SystemClock()`
unless a `clock` override is passed.

In `bridge.py`, extract pure helpers so they are easy to test directly and to
narrate in logs:

- `_MAX_MESSAGE_CHARS = 3500` (prefixed constant, not a bare magic number).
- `_FAILED_STOP_REASONS = frozenset({"error", "aborted", "none"})`.
- `_NOTICE_TAIL_LIMIT = 300` (the failure-notice stderr tail limit).
- `answer_filename(chat_id, completed_at) -> str`.
- `failure_notice(result) -> str`.
- `truncation_warning(stop_reason) -> str` (interpolates the reason into the
  warning; this lesson calls it with `"length"`).
- `_failed(result) -> bool`.

`Bridge._run_turn` flow after `result = await handle.result()`:

1. Log `turn_start` at spawn; `turn_spawn_failed` if `start()` raises `OSError`
   (send a scrubbed `turn failed to start: ...` notice; nothing to kill).
2. Choose the answer via the branches above; read
   `completed_at = self._clock.now()` when preparing the answer.
3. `await self._deliver(chat_id, update.message_id, answer)`.
4. Log the outcome (`turn_failed` or `turn_done` with `chars` and
   `truncated`). Note: L10 adds the intentional-stop branch before this; keep
   the structure ready for it.

`_deliver(chat_id, reply_to, text)` implements the threshold and calls the
Telegram port.

In `telegram.py`, extend the port and adapter with:

```python
async def send_document(
    self,
    chat_id: int,
    filename: str,
    data: bytes,
    reply_to: int | None = None,
) -> None: ...
```

Extend `_call` with the `data` and `files` parameters it needs for multipart
uploads (they were not needed before this lesson). Send the form field
`chat_id` as a string and optional `reply_to_message_id`, with
`files={"document": (filename, data, "text/markdown")}`; the adapter already
scrubs errors, so nothing new leaks here.

## Verify

### Automated

`pytest tests/test_bridge.py tests/test_pi_adapter.py tests/test_telegram_adapter.py`
green.

### Live check (real Telegram)

Run the service as in L4, then from your phone:

1. Ask for an answer longer than 4 000 characters, e.g. "Write 120 short lines,
   numbered 1 to 120, each saying line N." Confirm a `.md` document arrives
   (not a truncated message), download/inspect it, and check its bytes match
   what `pi` produced.
2. Ask for a very large answer so the model hits its output limit (stop reason
   `length`), and check the truncation warning is visible.
3. Force a failure if you can (e.g. point `SEBASTIAN_TELEGRAM_PI_BIN` at a
   nonexistent binary on a restart) and confirm you get a
   `turn failed to start: ...` notice instead of silence, with no token.

## If you get stuck

- Character vs byte count: the threshold uses characters; encoding to UTF-8
  happens only for the document bytes.
- Filename timestamp: use UTC (`timezone.utc`) and format
  `%Y%m%dT%H%M%SZ`, not local time.
- Prompts beginning with `-` or containing Markdown syntax: don't add escaping
  and don't set `parse_mode`; the answers are plain text.
- Token in notice: scrub at the end of notice construction, not only in the
  adapter.

## Reference

`e78471b` — `src/sebastian_telegram/bridge.py`; `tests/test_bridge.py`
(delivery tests), `tests/test_pi_adapter.py`, `tests/fixtures/{length,delta_stream}.jsonl`.
