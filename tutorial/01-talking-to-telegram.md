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

Extract the values this lesson's echo slice will use and print them:

```python
for raw in updates["result"]:
    msg = raw.get("message") or {}
    print(raw["update_id"], msg.get("chat", {}).get("id"),
          msg.get("message_id"), msg.get("text"))
```

Notice which paths hold the values, and what the echo slice will do with each:

| Bridge field | Raw Bot API path | Used in this lesson to |
|---|---|---|
| `update_id` | `raw["update_id"]` | advance the `getUpdates` offset past this update |
| `chat_id` | `raw["message"]["chat"]["id"]` | address the `sendMessage` echo |
| `message_id` | `raw["message"]["message_id"]` | thread the echo as a reply to this message |
| `text` | `raw["message"]["text"]` — only present on text messages | decide whether there is anything to echo, and what |

The raw update contains many more fields (for example
`raw["message"]["from"]["is_bot"]`), but this slice does not act on them, so
they are not part of the port model yet. Lesson 4 adds `from_bot` when it
introduces bot-sender filtering.

Also send a photo or a sticker if you can: it has no `text`, and a
non-message update (such as `edited_message`) has no `message` at all. Your
mapping must not crash on those.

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
- `base_url` must be configurable (`SEBASTIAN_TELEGRAM_API_BASE_URL`) so the
  adapter is not hard-wired to Telegram and tests can point it somewhere else.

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
- `message.from` may be missing for some message types. This lesson does not
  read it; Lesson 4 adds a default-false `from_bot` mapping for filtering.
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

Before deciding the shape of `Update`, state what the current slice actually
does: for each update, if it has a chat and text, echo the text back to that
chat as a reply to that message, and advance the offset past the update. Every
field in the port model exists for one of those jobs:

```python
@dataclass(frozen=True)
class Update:
    update_id: int          # advance the getUpdates offset past this update
    chat_id: int | None     # target of sendMessage
    message_id: int | None  # reply_to_message_id on the echo
    text: str | None        # what to echo; None means nothing to echo
```

Nothing else from the raw payload is carried yet. The real `message.from.is_bot`
field is a concrete example: this slice does not filter bot senders, so
mapping it now would leave a field with no job and no explanation. Lesson 4
extends this dataclass with `from_bot` when filtering needs it. The port model
grows with the slice that needs the field; it is not a partial copy of
Telegram's schema.

Why a dataclass in the adapter rather than passing raw dicts into the core?
The core then sees only the values it acts on, and the raw JSON paths are
confined to one mapping function in the adapter. Why not use a strict-typed
Telegram client library? Those libraries parse the whole update into fuller
models and can fail an entire batch on one missing required field; this adapter
deliberately maps only the fields the lesson uses and must not crash on
photos, non-message updates or malformed payloads.

Mapping from a raw update: take `raw["message"]` (non-message updates become
mostly-empty `Update`s that still carry `update_id`); then
`chat_id = message["chat"]["id"]`, `message_id = message["message_id"]`, and
`text` only when it is a string (photos/captions give `None`). Missing or
malformed fields must not crash the poll loop.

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

### Create the importable skeleton first

If you write the tests before the module exists, pytest stops at collection
with `ModuleNotFoundError` / `ImportError`. That only tells you a name is
missing; it does not exercise any behaviour. So before writing the tests,
create the following **empty structural shells**: the names, fields and method
signatures the tests will import. Do not implement their behaviour yet —
leave the method bodies as `raise NotImplementedError` (or `...` where the
body can do nothing). You will fill them in under “Build it” after watching
the tests fail for the right reason.

Keep the module path and names consistent between this skeleton, the tests,
and the examples below. The tutorial uses `src/sebastian_telegram/telegram.py`;
if you prefer a package layout such as `telegram_client/`, that is fine, but
then import from it consistently in both the code and the tests.

`src/sebastian_telegram/telegram.py` must define:

- `Update`: a frozen dataclass with exactly these fields and types:
  `update_id: int`, `chat_id: int | None`, `message_id: int | None`,
  `text: str | None`. Tests construct/compare these and read the four fields.
- `TelegramError`: an exception class; tests catch it and inspect its message.
- `Telegram`: a `Protocol` with two async methods:
  `get_updates(offset: int | None, timeout: int) -> list[Update]` and
  `send_message(chat_id: int, text: str, reply_to: int | None = None) -> None`.
  `FakeTelegram` implements this shape.
- `BotApiClient`: constructed as
  `BotApiClient(token: str, base_url: str, *, client: httpx.AsyncClient | None = None)`.
  It exposes the same two async methods as `Telegram`. The constructor only
  needs to accept (and may store) its arguments for now so tests can
  instantiate the client; the methods stay unimplemented.
- `_to_update(raw: dict) -> Update`: module-level function imported directly by
  the mapping tests.

A minimal skeleton looks like this:

```python
# src/sebastian_telegram/telegram.py
from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass(frozen=True)
class Update:
    update_id: int
    chat_id: int | None
    message_id: int | None
    text: str | None


class TelegramError(Exception):
    pass


class Telegram(Protocol):
    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]:
        ...

    async def send_message(
        self, chat_id: int, text: str, reply_to: int | None = None
    ) -> None:
        ...


class BotApiClient:
    def __init__(
        self,
        token: str,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.token = token
        self.base_url = base_url
        self._client = client

    async def get_updates(self, offset: int | None, timeout: int) -> list[Update]:
        raise NotImplementedError

    async def send_message(
        self, chat_id: int, text: str, reply_to: int | None = None
    ) -> None:
        raise NotImplementedError


def _to_update(raw: dict) -> Update:
    raise NotImplementedError
```

`src/sebastian_telegram/main.py` must expose the loop entry point the echo-loop
test imports:

- `async def run_echo_loop(telegram: Telegram, poll_timeout: int) -> None`.
  Leave its body as `raise NotImplementedError` for now. `cli()` can stay as
  the L0 placeholder until you wire the real client into it.

```python
# src/sebastian_telegram/main.py
from sebastian_telegram.telegram import Telegram


async def run_echo_loop(telegram: Telegram, poll_timeout: int) -> None:
    raise NotImplementedError


def cli() -> None:
    ...  # keep the L0 placeholder for now
```

You do not need stubs for private helpers such as `_url` or `_call` yet: no
test imports them directly. Add them when you implement `BotApiClient`.

After creating the skeleton, the tests below should collect successfully and
fail inside their bodies (`NotImplementedError` or failed assertions), not
during import. If pytest still reports `ModuleNotFoundError` or `ImportError`,
fix the skeleton names/module path before writing any behaviour.

### Testing without a server

Do **not** build a fake HTTP server for this lesson. It is a lot of code
(sockets, HTTP framing, `Content-Length`, connection close) and it still only
proves what your own handler returns. Test at two smaller seams instead:

- **HTTP boundary:** the built-in `httpx.MockTransport`. `BotApiClient` takes
  an injected `httpx.AsyncClient`; `MockTransport(handler)` hands the handler
  the fully built `httpx.Request` (URL, method, body) and expects an
  `httpx.Response`. No socket is opened, and `httpx` does the real work of
  building the request and parsing responses in both sync and async tests.
- **Loop boundary:** a tiny in-memory `FakeTelegram` implementing the
  `Telegram` Protocol. The echo loop only calls `get_updates` and
  `send_message`, so it does not need HTTP at all to be tested.

Drift risk is the real worry: inventing Telegram JSON by hand is how a fake
ends up accepting shapes the real API never sends. Capture raw payloads from
your notebook (`scratch/explore_telegram_api.ipynb` already contains real
`getMe`, `getUpdates` and `sendMessage` responses) and put them in test
constants/fixtures. Paste real shapes (text message, photo, `edited_message`)
rather than composing them from memory; only trim fields the adapter ignores,
and trim them all the same way.

There is no `fake_bot_api.py` module to build. A `MockTransport` handler is
just a function `(httpx.Request) -> httpx.Response`, so write it inline in the
test (or share a tiny fixture in the test file if several tests repeat it).
For example, recording requests and returning an empty update batch:

```python
import json

import httpx
from sebastian_telegram.telegram import BotApiClient


def recording_handler(seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": []})
    return handler
```

Then in the test:

```python
async def test_get_updates_sends_offset_and_timeout():
    seen: list[httpx.Request] = []
    transport = httpx.MockTransport(recording_handler(seen))
    async with httpx.AsyncClient(transport=transport) as http:
        client = BotApiClient("TEST:TOKEN", "http://fake.telegram", client=http)
        await client.get_updates(offset=5, timeout=30)

    request = seen[0]
    assert request.url.path == "/botTEST:TOKEN/getUpdates"
    assert json.loads(request.content) == {"offset": 5, "timeout": 30}
```

Inspect requests with `request.url.path` and `json.loads(request.content)`.
`httpx` has already encoded the JSON body, so this pins that the adapter really
sent JSON rather than form data. `MockTransport` accepts a sync handler even
when the client is `httpx.AsyncClient`.

The error tests are the same shape with a different handler body:

```python
# ok: false envelope
def api_error_handler(request):
    return httpx.Response(400, json={
        "ok": False, "error_code": 400,
        "description": "Bad Request: chat not found",
    })

# non-JSON gateway page
def html_error_handler(request):
    return httpx.Response(
        502,
        content=b"<html>bad gateway</html>",
        headers={"content-type": "text/html"},
    )

# transport error; attach the request when the error text should contain the URL
def connect_error_handler(request):
    raise httpx.ConnectError("connection refused", request=request)
```

MockTransport handlers return canned responses — they do not need to know
Telegram's offset semantics. The `getUpdates` mapping tests feed recorded raw
payloads straight into `_to_update`; the request tests only assert what the
client sent. If you want to test the loop's `getUpdates` plus `send_message`
interplay over HTTP, script the handler's responses in a list; but the loop
test below uses `FakeTelegram` and avoids HTTP entirely.

For the loop test, put a `FakeTelegram` next to it (`tests/fakes.py` or the
test module): it implements the same two-method Protocol, records every
`get_updates(offset, timeout)` call, records `send_message(chat_id, text,
reply_to)`, and returns scripted batches. Make `get_updates` yield to the
event loop (`await asyncio.sleep(0)`) and return `[]` once batches are
exhausted, so the test can cancel the loop after the expected reply without it
spinning. To make this injectable, put the loop in a function taking a
`Telegram`, e.g. `async def run_echo_loop(telegram: Telegram, poll_timeout:
int) -> None`, and let `cli()` wire the real `BotApiClient`. Tests in
`tests/test_telegram_adapter.py` (and `tests/test_echo_loop.py` if you prefer).

Each entry below names the test level/seam, the exact function or method under
test, and the setup it runs against:

- **Unit test (pure mapping, no HTTP, no `BotApiClient`)** —
  `test_get_updates_maps_messages_to_the_minimal_update_model`.
  - **Call under test:** `_to_update(raw)` directly, once per raw update dict.
    Despite the test name, this does not call `BotApiClient.get_updates`;
    you can rename it to `test_to_update_maps_...` if you prefer.
  - **Setup:** recorded raw update dicts copied from your notebook as test
    constants/fixtures: a text message, a photo message (no `text`), a
    non-message update such as `edited_message`, and a message with missing
    `chat`/`message_id`/`text` fields.
  - **Assert:** the four mapped fields (`update_id`, `chat_id`, `message_id`,
    `text`) come from the raw JSON paths shown above; a non-message update
    still carries its `update_id` with the other fields `None`; a photo gives
    `text=None`; missing/malformed fields do not raise.
- **HTTP-boundary test (real `BotApiClient` + `httpx.MockTransport`, no
  socket)** — `test_get_updates_sends_offset_and_timeout`.
  - **Call under test:** `await client.get_updates(offset=5, timeout=30)`, and
    a second case with `offset=None`.
  - **Setup:** `client = BotApiClient("TEST:TOKEN", "http://fake.telegram",
    client=http)` where `http` is an `httpx.AsyncClient` wired to
    `httpx.MockTransport(recording_handler(seen))`; the handler records each
    `httpx.Request` and returns `{"ok": True, "result": []}`.
  - **Assert:** request method is `POST`; `request.url.path` is
    `/botTEST:TOKEN/getUpdates`; `json.loads(request.content)` is
    `{"offset": 5, "timeout": 30}` for the first call and has `timeout` but
    no `offset` key when `offset=None`; `allowed_updates` is absent in both.
- **HTTP-boundary test (real `BotApiClient` + `MockTransport`, no socket)** —
  `test_send_message_is_plain_text_and_replies_to_the_trigger`.
  - **Call under test:** `await client.send_message(chat_id=111,
    text="echo: hi", reply_to=42)`, and a second call with `reply_to=None`.
  - **Setup:** same recording `MockTransport` setup as the previous test, but
    the handler returns `{"ok": True, "result": {"message_id": 99, ...}}`.
  - **Assert:** `request.url.path` ends with `/botTEST:TOKEN/sendMessage`;
    the JSON body has `chat_id`, `text`, and `reply_to_message_id=42` on the
    first call; `reply_to_message_id` is absent on the second; `parse_mode` is
    never present.
- **HTTP-boundary error test (`BotApiClient` + `MockTransport`)** —
  `test_a_failed_call_raises_telegram_error_with_the_api_description`.
  - **Call under test:** a public client method, e.g. `await
    client.get_updates(offset=None, timeout=0)`. Both public methods go
    through `_call`, so testing either one covers the shared error path;
    no need to call `_call` directly.
  - **Setup:** `MockTransport` handler returns HTTP 400 with body
    `{"ok": False, "error_code": 400, "description": "Bad Request: chat
    not found"}`.
  - **Assert:** `pytest.raises(TelegramError)` and the exception message
    contains `"Bad Request: chat not found"`.
- **HTTP-boundary error test (`BotApiClient` + `MockTransport`)** —
  `test_a_non_json_response_is_reported_without_crashing`.
  - **Call under test:** `await client.get_updates(offset=None, timeout=0)`.
  - **Setup:** `MockTransport` handler returns HTTP 502 with the HTML body
    `b"<html>bad gateway</html>"` and `content-type: text/html`.
  - **Assert:** a `TelegramError` is raised whose message mentions the method
    (`getUpdates`) and HTTP status (`502`), not a `JSONDecodeError`.
- **HTTP-boundary error test (`BotApiClient` + `MockTransport`)** —
  `test_a_transport_failure_reports_the_request_context`.
  - **Call under test:** `await client.get_updates(offset=None, timeout=0)`.
  - **Setup:** `MockTransport` handler raises `httpx.ConnectError("connection
    refused", request=request)`, attaching the request so its URL is present
    in the error.
  - **Assert:** a `TelegramError` is raised whose message mentions the method
    (`getUpdates`); in this naive lesson the message still contains the
    URL/token — you will flip this assertion in Lesson 2.
- **Loop-boundary integration test (real `run_echo_loop` + in-memory
  `FakeTelegram`, no HTTP)** —
  `test_the_echo_loop_replies_to_a_message_and_advances_the_offset`.
  - **Call under test:** `await run_echo_loop(fake, poll_timeout=30)` started
    as an `asyncio` task, then cancelled after the assertions are ready.
  - **Setup:** `FakeTelegram` is scripted with one batch containing
    `Update(update_id=100, chat_id=-42, message_id=7, text="hello")`, then
    empty batches; its `get_updates` records `(offset, timeout)` and yields to
    the event loop (`await asyncio.sleep(0)`) on every call. Wait until the
    fake has recorded the `send_message` reply and a second `get_updates`
    call, then cancel the task.
  - **Assert:** `FakeTelegram` recorded exactly one `send_message(-42,
    "echo: hello", reply_to=7)`; the first poll sent `offset=None,
    timeout=30`; the second poll sent the advanced offset `101` (`max
    update_id in the batch + 1`) and the same timeout.

Run `pytest`; with the skeleton in place, the tests now collect and fail
inside their bodies (`NotImplementedError` or failed assertions) because the
behaviour is not implemented yet. They should no longer fail at import.

## Build it

- `src/sebastian_telegram/telegram.py`:
  - `Update` dataclass, `TelegramError`, `Telegram` Protocol with the two
    methods.
  - `BotApiClient(token: str, base_url: str, *, client: httpx.AsyncClient |
    None = None)`. The caller supplies a client configured with an HTTP timeout
    larger than the poll timeout; if no client is injected, build one with such
    a timeout.
  - `_url(method)` builds `<base>/bot<token>/<method>` for
    `getUpdates`/`sendMessage`.
  - `_call(method, *, json)`: post, parse JSON if possible, check
    `body.get("ok")`, return `body["result"]`, raise `TelegramError`
    otherwise. In this naive version the error text may include the URL.
    (Form/multipart upload parameters are added in L5 with `sendDocument`.)
  - `get_updates(offset, timeout)` sends JSON `{"timeout": timeout}` plus
    `offset` only when it is not `None`; do **not** send `allowed_updates`;
    map each raw update with `_to_update`.
  - `send_message(chat_id, text, reply_to=None)` sends JSON `chat_id`, `text`,
    and `reply_to_message_id` only when `reply_to` is not `None`; no
    `parse_mode`.
  - `_to_update(raw)` maps the four fields above and handles non-message
    updates, missing `chat`/`message_id`/`text`, and non-string text.
- `src/sebastian_telegram/main.py`: replace the L0 placeholder `cli()` with a
  minimal echo loop (put the loop in `async def run_echo_loop(telegram:
  Telegram, poll_timeout: int) -> None` so tests can inject `FakeTelegram`):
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
  - filter out updates without a chat or without a string/truthy text. Bot
    sender filtering and the full filtering rules arrive in L4, along with the
    `from_bot` field they need.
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
- `MockTransport` handler not seeing the request you expected: it receives
  the final `httpx.Request`; use `request.url.path` and
  `json.loads(request.content)`, not `request.url` full-string matching.
- The echo loop spins hot in tests: `FakeTelegram.get_updates` should return
  `[]` promptly (after yielding), and the test should cancel the loop after
  the expected reply.

## Reference

`fe8708f` — `src/sebastian_telegram/telegram.py`,
`tests/test_telegram_adapter.py`. The hardened version of the adapter (retries,
scrubbing, upload/reaction methods) is in `92c9064`.
