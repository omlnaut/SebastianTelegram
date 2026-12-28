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

Before writing the adapter, spend twenty minutes talking to the Bot API
directly. You need to see the raw JSON, the method names, the request fields
and how long polling behaves in real time.

## Before coding: play with the Bot API

You can do all of this in a Jupyter notebook, an IPython REPL or a scratch
Python file. A notebook is convenient because each cell is one experiment and
you can inspect the raw dictionaries.

### 1. Make a bot and find a chat

- In Telegram, talk to **@BotFather**, run `/newbot`, and keep the token it
  gives you. It looks like `123456789:AA...`.
- Send your new bot a message from your own Telegram account (or add it to a
  group). A bot cannot message a chat that has never contacted it first.
- Export the token in the shell that starts the notebook:

  ```bash
  export SEBASTIAN_TELEGRAM_TOKEN='123456789:AA...'
  ```

  Do not put it in a notebook cell that might be committed or shared. In a
  notebook, `getpass.getpass()` also works. Lesson 2 moves the token to a
  `600` file; the environment variable is only for this lesson's playground
  and naive listener.

### 2. Call the methods from a notebook

The Bot API accepts JSON over HTTPS. This helper is enough for every
experiment in this lesson (it uses the synchronous `httpx` client; production
code later uses `async`):

```python
import os, time, httpx

TOKEN = os.environ["SEBASTIAN_TELEGRAM_TOKEN"]
BASE = "https://api.telegram.org"

def call(method, **params):
    url = f"{BASE}/bot{TOKEN}/{method}"
    response = httpx.post(url, json=params, timeout=120)
    print(response.status_code)
    print(response.json())
    return response.json()
```

Start with a smoke test that names no chat:

```python
call("getMe")
```

If the token is right you get `{"ok": true, "result": {"id": ..., "is_bot":
true, "first_name": ..., "username": ...}}`. If not, inspect the error
envelope — the token is part of the URL, which becomes important later.

Now ask for updates. `timeout=0` means "return immediately with whatever is
waiting":

```python
updates = call("getUpdates", timeout=0)
```

For each update, look at the fields. The one you just sent by hand will have
a shape like:

```json
{
  "update_id": 123456789,
  "message": {
    "message_id": 42,
    "from": {"id": 111, "is_bot": false, "first_name": "Ada"},
    "chat": {"id": 111, "type": "private"},
    "date": 1710000000,
    "text": "hello bot"
  }
}
```

Extract what the bridge needs and print it:

```python
for raw in updates["result"]:
    msg = raw.get("message") or {}
    print(raw["update_id"], msg.get("chat", {}).get("id"),
          msg.get("message_id"), (msg.get("from") or {}).get("is_bot"),
          msg.get("text"))
```

Notice which paths hold the values:

| Bridge field | Raw Bot API path |
|---|---|
| `update_id` | `raw["update_id"]` |
| `chat_id` | `raw["message"]["chat"]["id"]` |
| `message_id` | `raw["message"]["message_id"]` |
| `from_bot` | `raw["message"]["from"]["is_bot"]` (default `false`) |
| `text` | `raw["message"]["text"]` — only present on text messages |

Also send a photo, a sticker and a bot message if you can: they have no
`text`, and a non-message update (such as `edited_message`) has no `message`
at all. Your mapping must not crash on those.

Confirm the update by calling again with the next offset:

```python
next_offset = max(raw["update_id"] for raw in updates["result"]) + 1
call("getUpdates", offset=next_offset, timeout=0)
# -> {"ok": true, "result": []} unless a newer message arrived
```

Now send a message back. Use the chat id and message id from the update you
received:

```python
call("sendMessage", chat_id=111, text="echo: hello bot",
     reply_to_message_id=42)
```

Try sending `_underscores_`, `*stars*` and a backtick in `text`, and confirm
Telegram shows them literally. That is what "no `parse_mode`" means.

Finally, watch long polling happen. This call should block for about ten
seconds and then return an empty list; if you send the bot a message while it
is waiting, it returns as soon as the message arrives:

```python
started = time.monotonic()
call("getUpdates", offset=next_offset, timeout=10)
print(f"waited {time.monotonic() - started:.1f}s")
```

That experiment is the whole polling model: one request, one batch, one wait.

A shell equivalent of the smoke test is:

```bash
curl -s -X POST "https://api.telegram.org/bot$SEBASTIAN_TELEGRAM_TOKEN/getMe"
```

(Do not paste command lines containing the real token into the tutorial or a
log; `curl` errors can echo the URL too.)

## Concepts in depth

### The Bot API wire format

Every Bot API method is an HTTPS `POST` to:

```text
POST <base_url>/bot<TOKEN>/<method>
```

with a JSON body (or `application/x-www-form-urlencoded`, or multipart form
for uploads). The default base URL is `https://api.telegram.org`. The token is
part of the URL path, not a header:

```text
POST https://api.telegram.org/bot123456:ABC-DEF/getUpdates
```

Requests that take no parameters (`getMe`) may send an empty body; this
tutorial sends JSON consistently. Responses use a small envelope:

```json
{"ok": true, "result": ...}
```

or:

```json
{"ok": false, "error_code": 400, "description": "Bad Request: chat not found"}
```

- HTTP status and the JSON `ok` flag both matter. A 400 or 401 may still carry
  a JSON body with `ok: false` and a useful `description`; a proxy or
  gateway may return a non-JSON page entirely.
- `response.json()` can raise `ValueError`; catch it and describe the HTTP
  status instead of crashing with a JSON error.
- `response.raise_for_status()` is not required if you inspect
  `response.status_code` and the envelope yourself.
- For rate limits, Telegram may include `parameters.retry_after`; retry
  handling is Lesson 6, not this one.
- `base_url` must be configurable (`SEBASTIAN_TELEGRAM_API_BASE_URL`) so tests
  can point the adapter at a local fake server instead of Telegram.

The token being in the URL has consequences that shape the whole project:

- Every HTTP client exception that reports the request URL contains the token.
- Any log line that echoes a URL or a raw exception leaks the token.
- Any error message you build as `f"{method} {url}: {exc}"` leaks it.

At this stage the token comes from `SEBASTIAN_TELEGRAM_TOKEN` in the
environment. That is a deliberate temporary choice, not the design. In
Lesson 2 you will replace it with a `600` token file and scrubbing.

### Method reference for this lesson

Only three methods matter here:

| Method | Purpose | Parameters used here |
|---|---|---|
| `getMe` | Verify the token; learn the bot's identity | none |
| `getUpdates` | Receive updates and acknowledge earlier ones via `offset` | `offset`, `timeout` |
| `sendMessage` | Send a plain-text reply | `chat_id`, `text`, optional reply-to |

#### `getUpdates`

```text
POST <base_url>/bot<TOKEN>/getUpdates
Content-Type: application/json

{
  "offset": 123,     // optional integer
  "timeout": 30      // optional integer seconds, default 0
}
```

| Field | Type | Meaning |
|---|---|---|
| `offset` | integer, optional | Identifier of the first update to return. An update is considered confirmed as soon as `getUpdates` is called with an offset greater than its `update_id`. |
| `timeout` | integer, optional | How many seconds Telegram may hold the request open waiting for a new update. `0` means return immediately. Use a positive value for long polling. |
| `limit` | integer, optional | Maximum number of updates per batch (1–100, default 100). This lesson leaves it at the default. |
| `allowed_updates` | array of strings, optional | Restricts update types. **Do not send it in this project.** Leaving it out lets update types disabled by other tools stay disabled; receive everything and filter in the bridge core. |

Return value (`result`) is an array of `Update` objects (possibly empty).
Each `Update` has an integer `update_id` and at most one optional payload
field such as `message`, `edited_message`, `channel_post`, `callback_query`,
or `my_chat_member`. The fields needed for this lesson live under `message`:

```json
{
  "ok": true,
  "result": [
    {
      "update_id": 123,
      "message": {
        "message_id": 42,
        "from": {"id": 111, "is_bot": false, "first_name": "Ada"},
        "chat": {"id": 111, "type": "private"},
        "date": 1710000000,
        "text": "hello"
      }
    },
    {
      "update_id": 124,
      "edited_message": {"message_id": 42, "text": "changed"}
    }
  ]
}
```

Important edge cases:

- A batch can be empty: `{"ok": true, "result": []}`.
- `message.text` is absent for photos, stickers, documents, captions, joins
  and other non-text messages. Captions are not `text`.
- `message.from` may be missing for some message types; default `from_bot` to
  `false`.
- A non-message update has no `message` key. Keep its `update_id` (so the
  offset can advance past it) and treat the rest as empty.
- Chat IDs are negative for groups and supergroups.
- With `offset` omitted, Telegram returns all unconfirmed updates it still
  holds — potentially the backlog. With `offset=M`, it returns updates with
  `update_id >= M` and confirms earlier ones.

Telegram's own `getUpdates` docs are the authoritative source for the full
parameter list; the fields above are the complete set this lesson needs.

#### `sendMessage`

```text
POST <base_url>/bot<TOKEN>/sendMessage
Content-Type: application/json

{
  "chat_id": 111,
  "text": "echo: hello",
  "reply_to_message_id": 42
}
```

| Field | Type | Meaning |
|---|---|---|
| `chat_id` | integer or string, required | Target chat (integer id here; `@channelusername` is accepted by Telegram but not used by the bridge). |
| `text` | string, required | Message text to send. |
| `reply_to_message_id` | integer, optional | Reply to this message id. Pass the triggering update's `message_id`. |
| `parse_mode` | string, optional | Entity parsing mode (`MarkdownV2`, `HTML`, …). **Do not send it.** |

Why no `parse_mode`: answers are plain text, so `_underscores_`, `*stars*`
and backticks arrive literally. Telegram's legacy Markdown is not CommonMark,
and HTML mode requires escaping every `<`, `>`, and `&`; plain text avoids a
losing escaping game.

Note on reply field names: the current Bot API reference also documents
`reply_parameters` (an object such as `{"message_id": 42}`) as the newer
spelling. The reference implementation and this tutorial's tests use the flat
`reply_to_message_id` field. Keep that wire format here so your tests match;
if you later target a Bot API that rejects the old field, switch the adapter
and its test together.

`sendMessage` returns the sent message object inside `result`; the adapter only
needs to check `ok`. Uploads (`sendDocument`) and reactions
(`setMessageReaction`) will be added when a lesson needs them — not before.

### Mapping updates into the port model

The bridge core should depend on a small `Protocol`, not on `httpx`:

```python
class Telegram(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]: ...
    async def send_message(self, chat_id: int, text: str, reply_to: int | None = None) -> None: ...
```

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
mostly-empty `Update`s that still carry `update_id`); then
`chat_id = message["chat"]["id"]`, `message_id = message["message_id"]`,
`from_bot = message["from"]["is_bot"]`, and `text` only when it is a string
(photos/captions give `None`). Missing or malformed fields must not crash the
poll loop. The strict-typed Telegram libraries parse the whole update into
their fuller models and can fail the entire batch on one missing required
field; this adapter deliberately maps only the five fields it needs.

`BotApiClient` owns HTTP, URL construction, JSON handling and error shaping.
Its token is still a plain `str` in this lesson, and its error messages
deliberately include the request URL so the leak is visible.

### Long polling: how the client loop actually works

This is the part that is easy to get wrong if you only know the URL pattern.

A call to `getUpdates(offset, timeout)` is **one HTTP request that returns one
batch**. It is not a stream, a socket subscription, or a callback. The server
keeps the request open until either a new update arrives or `timeout` seconds
pass, then responds with a list (possibly empty). Your client is a
long-running loop around that one call:

```text
offset = None
loop forever:
    batch = await get_updates(offset, poll_timeout)
    if batch is not empty:
        offset = max(update_id in batch) + 1
        for update in batch:
            handle it
    (repeat immediately)
```

That is the entire shape. A few consequences:

- **Offset state lives across iterations.** Start with `offset = None` so the
  first call sees the backlog. After receiving a batch, set
  `offset = max(u.update_id for u in batch) + 1`; every later request sends
  that offset. The next request then returns only updates at or after it, and
  confirms the earlier ones. If you forget to advance the offset, Telegram
  keeps returning the same updates.
- **Advance once per batch, not once per update.** The offset confirms every
  update below it; setting it to the highest id + 1 covers the whole batch.
- **The loop waits in the HTTP request, not in a sleep.** With
  `poll_timeout = 30`, an idle client spends almost all its time awaiting one
  request. When the timeout expires, Telegram returns `[]` and the loop
  immediately starts the next poll. Do not add `asyncio.sleep(1)` between
  successful polls — that only slows down message pickup. Do add a short
  backoff (or at least a small sleep) after an error so a broken connection
  cannot spin the CPU and hammer Telegram.
- **`timeout=0` is for tests and backlog drains, not normal operation.** It
  returns immediately, so a loop using it with no updates becomes a hot
  request loop.
- **Use one long-lived HTTP client.** Create one `httpx.AsyncClient` per
  adapter and reuse it; creating a client (and TLS connection) per request is
  wasteful. In production the client lives for the whole process and is
  closed when the service stops.
- **The HTTP client timeout must be larger than the poll timeout.** `httpx`
  defaults to a 5-second timeout. If you ask Telegram to hold a poll for 30
  seconds with a 5-second client timeout, `httpx` aborts after 5 seconds
  every time, and you never see the long poll complete. Set the per-call HTTP
  timeout to at least `poll_timeout + 30` (the reference uses that margin).
  This is a different timeout from the `timeout` field in the JSON body.
- **Only one `getUpdates` request at a time per bot token.** Telegram is
  stateful about the polling cursor; a second concurrent poller gets
  `409 Conflict: terminated by other getUpdates request`. Do not run a
  notebook experiment while the bridge is running with the same token, and do
  not spawn a poll task per message. Sequential `await` calls in one loop are
  what you want.
- **Handle one failed poll without dying.** Wrap the poll (and the processing
  of a batch) in `try/except`; print/log the error, sleep briefly, and
  continue with the same offset (nothing was confirmed if the request failed).
  A single dead network connection must not stop the service.
- **Shutdown/Ctrl-C.** `asyncio.run(main())` cancels the main coroutine on
  `KeyboardInterrupt`. Use `async with httpx.AsyncClient(...)` or a
  `try/finally` that closes the client so the socket is released cleanly.
  Tests stop the loop by cancelling the task after the expected reply.

A syntax-level sketch of the loop (helpers are yours to write):

```python
async def run_forever():
    async with httpx.AsyncClient(timeout=poll_timeout + 30) as client:
        offset = None
        while True:
            try:
                updates = await fetch_updates(client, offset, poll_timeout)
            except TelegramError as exc:
                print(exc, file=sys.stderr)   # L1 deliberately leaks the URL
                await asyncio.sleep(1)
                continue

            if updates:
                # The reference/L4 advances past the batch before handling.
                offset = max(u.update_id for u in updates) + 1
                for update in updates:
                    if update.chat_id is not None and update.text:
                        await send_echo(client, update)
```

Notice there is no recursion and no thread per update: one coroutine awaits
the long poll, then awaits the reply, then loops. Later lessons add
concurrency (L8) and durable offsets (L7); this lesson keeps the loop naive.

In `asyncio`, while one coroutine is awaiting the HTTP response, the event
loop is free to run other tasks. In L1 the echo loop is the only task, so it
simply sits on the socket. That is why a long poll is cheap: it waits on the
network rather than polling in a tight loop.

### `httpx` details worth knowing

- Use one long-lived `httpx.AsyncClient` per adapter, not one per request.
- Long polls need a client timeout longer than the poll timeout (reference:
  poll timeout + 30 s).
- `httpx` raises `httpx.TransportError` subclasses (`ConnectError`,
  `ReadTimeout`, `ConnectTimeout`, `RemoteProtocolError`, ...) for network
  problems and returns a `Response` for HTTP statuses;
  `response.raise_for_status()` is not required if you inspect
  `response.status_code` yourself.
- A body that is not valid JSON should be treated as absent; describe the HTTP
  status instead of crashing with a JSON error.
- `response.json()` can fail with `ValueError`; catch it.
- The request's token-bearing URL appears in transport exception text and in
  HTTP request debug logs, which is exactly why the adapter boundary will
  scrub in Lesson 2.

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
  "result": true}`;
- a way to return a deliberately malformed/non-JSON response or an
  `{ok: false, description: ...}` error for the error tests.

The fake should parse and record the JSON body regardless of whether the
adapter sends JSON or form encoding, and should answer immediately even when
the request says `timeout` — otherwise the tests will wait 30 seconds for the
fake's long poll to expire. Send `Content-Length` and `Connection: close` so a
simple one-request-per-connection server cannot hang.

You will extend this same server with scripted failures in Lesson 6. Tests in
`tests/test_telegram_adapter.py`:

- `test_get_updates_maps_messages_to_the_minimal_update_model` — message
  fields; also non-message update, bot sender, photo message (`text=None`),
  and missing fields must not crash. Assert the mapping against the exact raw
  JSON paths shown above.
- `test_get_updates_sends_offset_and_timeout` — request path ends with
  `/bot<token>/getUpdates`; JSON body contains `timeout` and, when given,
  `offset`; `allowed_updates` is absent. When `offset=None`, assert the body
  has no `offset` key (or whatever convention you choose and pin it).
- `test_send_message_is_plain_text_and_replies_to_the_trigger` — JSON has
  `chat_id`, `text`, optional `reply_to_message_id`, and no `parse_mode`.
- `test_a_failed_call_raises_telegram_error_with_the_api_description` — an
  `ok: false` response with `description` becomes a `TelegramError` containing
  that description.
- `test_a_non_json_response_is_reported_without_crashing` — a raw HTML/empty
  body raises a `TelegramError` mentioning the method/status instead of a
  `JSONDecodeError`.
- `test_a_transport_failure_reports_the_request_context` — a connection error
  becomes a `TelegramError` that mentions the method (and, in this naive
  version, still includes the URL/token — you will flip this assertion in
  Lesson 2).
- `test_the_echo_loop_replies_to_a_message_and_advances_the_offset` — run the
  minimal listener against the fake server: one inbound message produces one
  `echo:` reply, and the next poll sends the advanced offset (the max
  `update_id` in the batch + 1). Cancel the task after the reply; the fake
  returns empty batches promptly, so an uncancelled loop would spin.

Run `pytest`; the tests fail because `telegram.py` and the echo loop do not
exist yet.

## Build it

- `src/sebastian_telegram/telegram.py`:
  - `Update` dataclass, `TelegramError`, `Telegram` Protocol with the two
    methods.
  - `BotApiClient(token: str, base_url: str, *, client: httpx.AsyncClient |
    None = None, timeout: float = 30.0)`. `timeout` here is the HTTP margin;
    `get_updates` uses `timeout + margin` (or at minimum a value larger than
    the poll timeout).
  - `_url(method)` builds `<base>/bot<token>/<method>` for
    `getUpdates`/`sendMessage`.
  - `_call(method, *, json=?, data=?, files=?, timeout=?)`: post, parse JSON
    if possible, check `body.get("ok")`, return `body["result"]`, raise
    `TelegramError` otherwise. In this naive version the error text may
    include the URL.
  - `get_updates(offset, timeout)` sends JSON `{"timeout": timeout}` plus
    `offset` only when it is not `None`; do **not** send `allowed_updates`;
    map each raw update with `_to_update`.
  - `send_message(chat_id, text, reply_to=None)` sends JSON `chat_id`, `text`,
    and `reply_to_message_id` only when `reply_to` is not `None`; no
    `parse_mode`.
  - `_to_update(raw)` handles message fields, non-message updates, missing
    `from`/`chat`/`text`, and non-string text.
- `src/sebastian_telegram/main.py`: replace the L0 placeholder `cli()` with a
  minimal echo loop:
  - read `SEBASTIAN_TELEGRAM_TOKEN` (fail with a plain message if absent),
    `SEBASTIAN_TELEGRAM_API_BASE_URL` (default
    `https://api.telegram.org`), `SEBASTIAN_TELEGRAM_POLL_TIMEOUT` (default
    `30`);
  - create one `BotApiClient` and loop forever with
    `await get_updates(offset, timeout)`; create the `httpx.AsyncClient` once
    and give it an HTTP timeout longer than the poll timeout;
  - advance `offset = max(update_id) + 1` after receiving each non-empty
    batch (before handling, as L4 will pin), and keep the same offset for
    empty batches;
  - for each update with a chat and text, call `send_message(chat_id,
    f"echo: {text}", reply_to=message_id)`;
  - on error, print the raw exception (including URL) to stderr and continue;
    a short sleep after an error avoids a hot error loop;
  - filter out updates without a chat or without a string/truthy text, and
    ignore bot senders only if you choose to add that early — the full
    filtering rules arrive in L4.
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
literal `_underscores_` and `*stars*` not turned into formatting. Leave it idle
for longer than the poll timeout and confirm it doesn't spin or error; send
another message and confirm it picks up immediately. Check that the reply is
threaded to your triggering message (`reply_to_message_id` worked).

Now force the failure that motivates Lesson 2. Either use a wrong token or
temporarily point `SEBASTIAN_TELEGRAM_API_BASE_URL` at a port where nothing
listens, then send/trigger a poll. The raw error printed to your terminal
contains the request URL — and therefore the token. Keep that output in mind;
Lesson 2 removes it.

Stop the loop with Ctrl-C.

## If you get stuck

- `Conflict: terminated by other getUpdates request` means another process
  (an old notebook experiment, a script or a webhook) is polling the same
  token. Stop the other poller; only one `getUpdates` loop may run at a time.
- `401 Unauthorized` in the notebook: the token is malformed or revoked; check
  `getMe` first.
- `httpx` times out around 5 seconds even though you passed `timeout=30` in the
  body: you are configuring the server-side poll timeout but leaving the HTTP
  client timeout at its default. Set the HTTP client/per-request timeout
  larger than the poll timeout.
- `getUpdates` keeps returning the same old message: you did not send the
  advanced `offset` on the next call, or you used `None` again. Remember
  `offset = max(update_id) + 1`.
- An idle bridge burns CPU or makes thousands of requests: you are polling
  with `timeout=0`, or you are retrying in a tight error loop without a sleep.
- `chat not found` when sending: the chat must have started the bot first; use
  your own user ID from `getUpdates`.
- A local fake server hanging: make sure it sends `Content-Length` and closes
  the connection; use `Connection: close`.
- The echo loop spins hot in tests: the fake server should return an empty
  update list promptly, and the test should cancel the loop after the expected
  reply.

## Reference

`fe8708f` — `src/sebastian_telegram/telegram.py`,
`tests/test_telegram_adapter.py`. The hardened version of the adapter (retries,
scrubbing, upload/reaction methods) is in `92c9064`.
