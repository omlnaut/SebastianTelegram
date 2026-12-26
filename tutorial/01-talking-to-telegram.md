# L1 — Talking to Telegram (naive listener)

**Depth:** D (external protocol, HTTP, error surfaces)
**Reference:** `fe8708f` — `telegram.py`; later hardened in `92c9064`

## Why this step

The bridge has no inbound port and needs no public hostname. Telegram's **long
polling** gives it a one-way pull: the service asks `getUpdates`, Telegram holds
the request open up to the timeout, and returns new updates. Outbound, the
service calls `sendMessage`.

This lesson builds the smallest useful listener: poll updates, print or echo
them back, and run it against a real bot. It deliberately uses the simplest
token handling — an environment variable — and the obvious error logging, so
that the token leak is something you observe before Lesson 2 fixes it.

## Concepts in depth

### Bot API basics

Every method is:

```text
POST <base_url>/bot<TOKEN>/<method>
```

with a JSON body (or multipart form for uploads). Responses are either:

```json
{"ok": true, "result": ...}
```

or:

```json
{"ok": false, "error_code": 400, "description": "Bad Request: ..."}
```

The token is part of the URL path. That is central to the whole project:

- Every HTTP client exception that reports the request URL contains the token.
- Any log line that echoes a URL or a raw exception leaks the token.
- The `base_url` must be configurable (`SEBASTIAN_TELEGRAM_API_BASE_URL`) so
  tests can point the adapter at a local fake server instead of Telegram.

At this stage the token comes from `SEBASTIAN_TELEGRAM_TOKEN` in the
environment. That is a deliberate temporary choice, not the design. In
Lesson 2 you will replace it with a `600` token file and scrubbing.

### Long polling and offsets

`getUpdates(timeout=N, offset=M)`:

- With `offset=M`, Telegram returns updates with `update_id >= M` and considers
  the earlier ones confirmed (they will not be returned again).
- Without `offset`, it returns every unconfirmed update it still holds: the
  backlog, which can include messages from the last ~24 hours.
- `timeout` is how long Telegram may hold the request open waiting for a new
  update. A timeout of `0` asks "what is there right now?" and returns
  immediately.
- The adapter must **not** send `allowed_updates`. If the bridge asks only for
  messages, update types disabled by other tools can stay disabled; ask for
  everything and filter in the bridge core.

Keep only the fields the bridge needs:

```python
@dataclass(frozen=True)
class Update:
    update_id: int
    chat_id: int | None
    message_id: int | None
    from_bot: bool
    text: str | None
```

Mapping from a raw update: take `raw["message"]` (non-message updates become
mostly-empty `Update`s); `chat_id = message["chat"]["id"]`,
`message_id = message["message_id"]`, `from_bot = message["from"]["is_bot"]`,
and `text` only when it is a string (photos/captions give `None`). Missing or
malformed fields must not crash the poll loop.

### Sending

- `sendMessage` takes `chat_id`, `text`, and optionally `reply_to_message_id`.
- Send **no `parse_mode`**. Answers are plain text, so `_underscores_`,
  `*stars*` and backticks arrive literally. Telegram's legacy Markdown is not
  CommonMark, and HTML mode requires escaping every `<`, `>`, `&`; plain text
  avoids a losing escaping game.
- Uploads (`sendDocument`) and reactions (`setMessageReaction`) will be added
  when a lesson needs them — not before.

### The port and the adapter

The bridge core should depend on a small `Protocol`, not on `httpx`:

```python
class Telegram(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]: ...
    async def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None: ...
```

`BotApiClient` owns HTTP, URL construction, JSON handling and error shaping.
Its token is still a plain `str` in this lesson, and its error messages
deliberately include the request URL so the leak is visible.

### `httpx` details worth knowing

- Use one long-lived `httpx.AsyncClient` per adapter, not one per request.
- Long polls need a client timeout longer than the poll timeout (reference:
  poll timeout + 30 s).
- `httpx` raises `httpx.TransportError` subclasses for network problems and
  returns a `Response` for HTTP statuses; `response.raise_for_status()` is not
  required if you inspect `response.status_code` yourself.
- A body that is not valid JSON should be treated as absent; describe the HTTP
  status instead of crashing with a JSON error.
- `response.json()` can fail with `ValueError`; catch it.

### The leak you are about to create

A typical `httpx` transport exception renders like:

```text
ConnectError: All connection attempts failed
```

and an HTTP status exception or a hand-built message containing
`f"{method} {url}: {exc}"` renders the URL:

```text
sendMessage https://api.telegram.org/bot123456:ABC-DEF/getUpdates: ...
```

If you log that exception or embed it in your own `TelegramError`, the token
is now in your terminal, your log file, and later the journal. The naive
listener in this lesson does exactly that on purpose; Lesson 2 makes it
impossible.

## Write these failing tests first

First add the dependencies this lesson actually needs:

- runtime: `httpx>=0.27`
- dev: `pytest-asyncio>=0.24`
- `[tool.pytest.ini_options]`: `asyncio_mode = "auto"` and
  `asyncio_default_fixture_loop_scope = "function"`
- `pip install -e '.[dev]'` again.

Build a minimal `tests/fake_bot_api.py`: a local HTTP/1.1 server on an
ephemeral port (`127.0.0.1:0`), one request per connection, with:

- `base_url` exposing `http://127.0.0.1:<port>`;
- a queue of updates returned by `getUpdates`;
- recorded requests (method, path, parsed JSON body);
- `sendMessage` recording the parsed body and replying `{"ok": true,
  "result": true}`.

You will extend this same server with scripted failures in Lesson 6. Tests in
`tests/test_telegram_adapter.py`:

- `test_get_updates_maps_messages_to_the_minimal_update_model` — message
  fields; also non-message update, bot sender, photo message (`text=None`),
  and missing fields must not crash.
- `test_get_updates_sends_offset_and_timeout` — request path ends with
  `/bot<token>/getUpdates`; JSON body contains `timeout` and, when given,
  `offset`; `allowed_updates` is absent.
- `test_send_message_is_plain_text_and_replies_to_the_trigger` — JSON has
  `chat_id`, `text`, optional `reply_to_message_id`, and no `parse_mode`.
- `test_a_failed_call_raises_telegram_error_with_the_api_description` — an
  `ok: false` response with `description` becomes a `TelegramError` containing
  that description.
- `test_a_transport_failure_reports_the_request_context` — a connection error
  becomes a `TelegramError` that mentions the method (and, in this naive
  version, still includes the URL/token — you will flip this assertion in
  Lesson 2).
- `test_the_echo_loop_replies_to_a_message_and_advances_the_offset` — run the
  minimal listener against the fake server: one inbound message produces one
  `echo:` reply, and the next poll sends the advanced offset.

Run `pytest`; the tests fail because `telegram.py` and the echo loop do not
exist yet.

## Build it

- `src/sebastian_telegram/telegram.py`:
  - `Update` dataclass, `TelegramError`, `Telegram` Protocol with the two
    methods.
  - `BotApiClient(token: str, base_url: str, *, client: httpx.AsyncClient |
    None = None, timeout: float = 30.0)`.
  - `_url(method)` builds `<base>/bot<token>/<method>`.
  - `_call(method, *, json=?, timeout=?)`: post, parse JSON if possible, check
    `ok`, raise `TelegramError` otherwise. In this naive version the error text
    may include the URL.
  - `get_updates` sends `timeout` and optional `offset`, maps raw updates.
  - `send_message` sends JSON without `parse_mode`.
  - `_to_update(raw)`.
- `src/sebastian_telegram/main.py`: replace the L0 placeholder `cli()` with a
  minimal echo loop:
  - read `SEBASTIAN_TELEGRAM_TOKEN` (fail with a plain message if absent),
    `SEBASTIAN_TELEGRAM_API_BASE_URL` (default
    `https://api.telegram.org`), `SEBASTIAN_TELEGRAM_POLL_TIMEOUT` (default
    `30`);
  - create `BotApiClient` and loop `get_updates(offset, timeout)`;
  - advance `offset = max(update_id) + 1` after each batch;
  - for each update with a chat and text, call `send_message(chat_id,
    f"echo: {text}", reply_to=message_id)`;
  - on error, print the raw exception (including URL) to stderr and continue.
- Do **not** add allowlist, `pi`, config validation, secrets or logging
  infrastructure yet. Those are the next lessons.

## Verify

### Automated

`pytest tests/test_telegram_adapter.py` green.

### Live check (real Telegram)

Create a bot with BotFather, get your chat ID (send the bot a message and read
it from `getUpdates`), and run with the token in the environment:

```bash
SEBASTIAN_TELEGRAM_TOKEN='123456:ABC...' .venv/bin/sebastian-telegram
```

Send the bot a message from your phone. You should see `echo: ...` arrive, and
literal `_underscores_` and `*stars*` not turned into formatting.

Now force the failure that motivates Lesson 2. Either use a wrong token or
temporarily point `SEBASTIAN_TELEGRAM_API_BASE_URL` at a port where nothing
listens, then send/trigger a poll. The raw error printed to your terminal
contains the request URL — and therefore the token. Keep that output in mind;
Lesson 2 removes it.

Stop the loop with Ctrl-C.

## If you get stuck

- `Conflict: terminated by other getUpdates request` means another process
  (an old script or webhook) is polling the same token.
- `chat not found` when sending: the chat must have started the bot first; use
  your own user ID from `getUpdates`.
- A local fake server hanging: make sure it sends `Content-Length` and closes
  the connection; use `Connection: close`.
- The echo loop spins hot in tests: the fake server should return an empty
  update list promptly, or the test should cancel the loop after the expected
  reply.

## Reference

`fe8708f` — `src/sebastian_telegram/telegram.py`,
`tests/test_telegram_adapter.py`. The hardened version of the adapter (retries,
scrubbing, upload/reaction methods) is in `92c9064`.
