# L2 — Talking to Telegram

**Depth:** D (external systems)
**Reference:** `fe8708f` — `telegram.py`; tests `test_telegram_adapter.py`;
later `92c9064` adds retries/scrubbing

## Why this step

The bridge has no inbound port and needs no public hostname. Telegram's **long
polling** gives it a one-way pull: the service asks `getUpdates`, Telegram holds
the request open up to the timeout, and returns new updates. Outbound, the
service calls `sendMessage` (and later `sendDocument` and
`setMessageReaction`).

This lesson builds the port and a thin HTTP adapter — and gets a real bot to
answer a message by hand before `pi` enters the picture.

## Concepts

### Bot API basics

Every method is `POST <base_url>/bot<TOKEN>/<method>`, with JSON body or
multipart form. Responses are `{"ok": true, "result": ...}` or
`{"ok": false, "error_code": ..., "description": ...}`.

URLs carry the token. That means:

- The token must be scrubbed out of any URL or exception text before it can
  become a log line or an exception message.
- `base_url` is configurable (`SEBASTIAN_TELEGRAM_API_BASE_URL`) precisely so
  tests can point at a local fake server.

### Long polling and offsets

`getUpdates(timeout=N, offset=M)`:

- With `offset`, Telegram returns updates with `update_id >= M`, and considers
  the earlier ones confirmed.
- Without `offset`, it returns everything unconfirmed still held (the backlog).
- A timeout of `0` asks "what's there now?" and returns immediately.
- The adapter does **not** set `allowed_updates`: if the bridge only asks for
  messages, Telegram may stop delivering other update types whose types were
  disabled elsewhere. Ask for everything and filter in the core.

The bridge only needs a minimal `Update` model:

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
mostly-empty `Update`s); `chat_id = message.chat.id`, `message_id =
message.message_id`, `from_bot = message.from.is_bot`, and `text` only if it
is a string (captions/photos give `None`).

### Sending

- `sendMessage(chat_id, text, reply_to_message_id=?)` with **no `parse_mode`**:
  the answer is plain text, so Markdown/HTML characters arrive intact.
  Telegram's "Markdown" is not CommonMark, so escaping is a losing game.
- `sendDocument` is multipart form upload: `chat_id`, optional `caption` and
  `reply_to_message_id`, and a file field named `document` with filename,
  bytes and content type (`text/markdown` later).
- `setMessageReaction` takes
  `{"chat_id": ..., "message_id": ..., "reaction": [{"type": "emoji", "emoji": "👀"}]}`.

### The port and the adapter

The core depends on a `Protocol` with four async methods:
`get_updates(offset, timeout)`, `send_message(chat_id, text, reply_to=None)`,
`send_document(chat_id, filename, data, caption=None, reply_to=None)`,
`set_reaction(chat_id, message_id, emoji)`.

`BotApiClient` owns HTTP, URL construction, error shaping and token scrubbing.
It raises one exception type, `TelegramError`, whose message is already
scrubbed. Retries and 429 handling come in L6; this lesson has a single attempt
per call.

### `httpx` details worth knowing

- Use one long-lived `httpx.AsyncClient` per adapter; `await client.post(...)`.
- Long polls need a client timeout longer than the poll timeout (reference:
  poll timeout + 30 s).
- Transport failures (`httpx.TransportError`) and HTTP error statuses are
  distinct; wrap both into `TelegramError`.
- For malformed non-JSON responses, treat the body as absent and describe the
  HTTP status.

## Write these failing tests first

Design tests around a small fake HTTP layer or a local server. The reference
stubs the client (`httpx.MockTransport` or a fake client passed into
`BotApiClient`) for adapter unit tests; L6 adds a real local HTTP server. Test
at the adapter boundary:

- `test_get_updates_maps_messages_to_the_minimal_update_model` — feed a raw
  update with message fields and assert the `Update` fields; also test a
  non-message update, a bot sender, non-text message (`text=None`), and an
  update with missing fields.
- `test_get_updates_sends_offset_and_timeout` — request URL ends with
  `/bot<token>/getUpdates`, JSON body contains `timeout` and (when given)
  `offset`; `allowed_updates` is absent.
- `test_get_updates_does_not_narrow_the_update_types_it_asks_for` — guard
  against `allowed_updates` sneaking back in.
- `test_send_message_is_plain_text_and_replies_to_the_trigger` — JSON has
  `chat_id`, `text`, optional `reply_to_message_id`, and no `parse_mode`.
- `test_send_document_uploads_the_exact_bytes` — multipart has `chat_id`, the
  `document` part with filename, bytes and `text/markdown` content type,
  optional caption/reply_to.
- `test_set_reaction_sends_one_emoji` — payload shape above.
- `test_a_failed_call_raises_telegram_error_with_the_api_description` — `ok:
  false` with `description` becomes a `TelegramError` containing that text.
- `test_transport_errors_never_leak_the_token_even_via_a_request_url` — make
  the client raise an error whose message embeds the full URL; assert the
  token is not in the raised error message.
- `test_api_errors_are_scrubbed_too` — a description containing the token is
  scrubbed in the raised message.

## Build it

- `telegram.py`:
  - `Update` dataclass, `TelegramError`, `Telegram` Protocol.
  - `BotApiClient(token: Secret, base_url: str, *, client=None, logger=None,
    ...)`; expose `_url`/internal helper factoring so scrubbing can be tested.
  - Single-attempt `_call(method, json=?, data=?, files=?, timeout=?)`:
    post, parse JSON if possible, check `ok`, raise `TelegramError` otherwise,
    scrub the message.
  - `_to_update(raw)` classmethod/static function.
- Keep `httpx.AsyncClient` injectable for tests (or accept a transport).

## Verify

### Automated

`pytest tests/test_telegram_adapter.py` green.

### Live echo check (real Telegram)

Write a **throwaway** script (do not keep it in the package) that builds a
`BotApiClient` with your real token file (`chmod 600`) and allowlisted chat ID,
then loops:

1. `updates = await client.get_updates(offset, 30)`
2. For each update, advance `offset = update.update_id + 1`, and if
   `chat_id` is yours and `text` is set, `await client.send_message(chat_id,
   f"echo: {text}", reply_to=message_id)`.

Send a message from your phone, watch the reply arrive, and check `text`
containing `_underscores_` and `*stars*` arrives literally (no parse_mode).
Stop the loop with Ctrl-C. Print the token nowhere.

## If you get stuck

- Bot returning `Conflict: terminated by other getUpdates request` means
  another process (maybe a webhook or an old script) is polling the same token.
- Sending fails with "chat not found": the chat must have started the bot
  first; use your own user ID from `getUpdates`.
- A local fake server is easier for tests than mocking `httpx` internals if you
  prefer real HTTP; L6 builds one. Either is fine here.

## Reference

`fe8708f` — `src/sebastian_telegram/telegram.py`,
`tests/test_telegram_adapter.py`.
