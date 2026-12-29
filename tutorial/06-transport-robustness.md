# L6 — Transport robustness

**Depth:** D (reliability/security)
**Reference:** `92c9064` (#3), fix in `b46af86` — `telegram.py`, `bridge.py`;
tests `test_transport_robustness.py`, `test_telegram_adapter.py`,
`tests/fake_bot_api.py` (the reference used a local HTTP server; this tutorial
keeps the `httpx.MockTransport` fake from L1 until L12 needs real sockets)

## Why this step

The Bot API adapter is on the network from the first request to the last. A
single poll timeout or a Telegram 5xx currently kills nothing — it just logs —
but a `sendMessage` failure loses an answer, and a naive retry loop on
`sendMessage` can post the answer twice. The poll loop must survive blips
without restarting the service, and the token must stay out of every error.

## Concepts

### Retry with backoff

One retrying path for every Bot API call:

- Attempts: up to 5.
- Backoff: 0.5 s, 1 s, 2 s, 4 s (`base * 2^(attempt-1)`, capped at 30 s).
- Retryable HTTP statuses: `429`, `500`, `502`, `503`, `504`.
- `429` is obeyed: wait Telegram's `retry_after` seconds instead of the
  exponential delay. It lives in `body["parameters"]["retry_after"]`; fall back
  to the `Retry-After` header; ignore negative/non-numeric values.
- Each retry logs `event=http_retry` with `method`, `attempt`, `delay`, optional
  `status` and scrubbed `error`.

The sleep function is injectable (`sleep=asyncio.sleep` by default) so tests
record delays without waiting.

### The idempotency rule (the subtle part)

"Was the request delivered?" has three answers:

1. **Provably not delivered** — connection never opened:
   `httpx.ConnectError`, `httpx.ConnectTimeout`, `httpx.PoolTimeout`. Safe to
   retry any method.
2. **Explicitly rejected** — an HTTP response arrived with 429/5xx, or `ok:
   false`. The server says it did not process it as a success, so retry.
3. **Unknown outcome** — the connection was opened but the response never
   arrived, e.g. `ReadTimeout`, `RemoteProtocolError`, connection reset after
   sending. The server may have processed it.

Consequences:

- **Repeatable methods** (`getUpdates`) may be retried on any transport
  failure. (Later, when a repeatable reaction method is added, it joins this
  set.)
- **Non-repeatable methods** (`sendMessage`, `sendDocument`) are retried only
  in cases 1 and 2. On an unknown outcome they **fail** (raise
  `TelegramError`) rather than risk a duplicate message. A failed delivery
  leaves the update unhandled (L7).

This is why retries live in the adapter, once: if the bridge retried
`sendMessage` too, ownership would be split and duplicates more likely.

### Poll loop ownership of retries

- The adapter owns retry policy. The bridge does **no** retrying: a terminal
  `TelegramError` from `get_updates` is logged once as `poll_failed` and the
  loop polls again.
- A poll that dies mid-flight is retried inside the adapter; if all attempts
  fail, the next loop iteration starts a fresh poll from the saved offset. A
  network blip never restarts the service.

### Scrubbing at every boundary

- Errors from `httpx` often include the request URL (which contains the token).
  `TelegramError` messages and retry log fields go through
  `scrub_exception(exc, token)`; `_call` scrubs descriptions before raising.
- The logging filter from L2 is the backstop, not the primary defence.
- `getUpdates` must not send `allowed_updates` (see L1).

## Write these failing tests first

### Create the importable skeleton and test helpers first

Only the adapter constructor changes shape in production code. Add these
keyword options to `BotApiClient.__init__` (keeping dummy bodies; storing the
options is fine, retry logic is not):

```python
class BotApiClient:
    def __init__(
        self,
        token: Secret,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        logger: logging.Logger | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        max_attempts: int = 5,
        backoff_base: float = 0.5,
        backoff_cap: float = 30.0,
    ) -> None:
        ...  # accept/store; existing L2 method bodies stay unimplemented
```

The internal helpers `_call`, `_retry`, `_retry_after`, `_describe` and the
constants `_RETRYABLE_STATUS`, `_IDEMPOTENT_METHODS`, `_NOT_DELIVERED` are not
imported by tests; add them while implementing.

Add `RecordingSleeper` to the test doubles (`tests/fakes.py` or the test
module): an async callable `__call__(delay: float) -> None` whose only job is
appending each delay to a `delays` list, so retry tests never wait. Keep the
`httpx.MockTransport` handlers inline in the tests; no server is needed. A
small local helper in `tests/test_transport_robustness.py` is enough:

```python
from collections import deque
import httpx

# Each outcome is an httpx.Response, an httpx exception to raise, or a
# callable taking the request (for URL-bearing exceptions).
def scripted_handler(outcomes, seen):
    pending = deque(outcomes)
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if pending:
            outcome = pending.popleft()
        else:
            method = request.url.path.rsplit("/", 1)[-1]
            result = [] if method == "getUpdates" else True
            outcome = httpx.Response(200, json={"ok": True, "result": result})
        if isinstance(outcome, Exception):
            raise outcome
        if callable(outcome):
            return outcome(request)
        return outcome
    return handler
```

- `seen` is the list of `httpx.Request`s; assert count, URL path, and
  `json.loads(request.content)` (body/headers).
- When a script is exhausted the handler answers successfully, mirroring L1.
- A dropped connection mid-poll is a handler raising
  `httpx.RemoteProtocolError` or `httpx.ReadTimeout`; a pre-connection
  failure is `httpx.ConnectError`. The callable form lets the exception carry
  the request:

  ```python
  def read_timeout(request: httpx.Request) -> httpx.Response:
      raise httpx.ReadTimeout("timed out", request=request)
  ```

Each retry test builds `BotApiClient(Secret(TOKEN), "http://fake.telegram",
client=AsyncClient(transport=MockTransport(handler)), logger=configured_logger,
sleep=recorder)` and asserts both HTTP effects and recorded sleeps/logs.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

In `tests/test_transport_robustness.py` (HTTP-boundary `BotApiClient` +
`MockTransport` + `RecordingSleeper`, no sockets):

- **HTTP-boundary retry test** —
  `test_a_500_twice_then_200_sends_exactly_one_message_and_logs_the_retries`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** scripted handler returns two 500 `ok: false` responses then
    `ok: true`; `RecordingSleeper`; logger capturing lines.
  - **Assert:** call returns once; 3 recorded requests; sleeper delays
    `[0.5, 1.0]`; two `http_retry` lines with method/attempt/delay/status and
    no token.
- **HTTP-boundary retry test** —
  `test_a_429_carrying_retry_after_three_waits_three_seconds_first`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** first response HTTP 429 with
    `body["parameters"]["retry_after"] = 3`, then 200 `ok: true`.
  - **Assert:** sleeper delays start with `3.0`, then the next backoff if more
    attempts are scripted.
- **HTTP-boundary retry test** —
  `test_a_429_without_body_retry_after_uses_the_retry_after_header`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** first response HTTP 429 with a `Retry-After` header and no body
    `parameters.retry_after`, then 200.
  - **Assert:** sleeper delay uses the header value.
- **HTTP-boundary retry test** — `test_a_connection_reset_mid_poll_resumes_polling`.
  - **Call under test:** `await client.get_updates(offset=..., timeout=30)`.
  - **Setup:** scripted handler raises `httpx.RemoteProtocolError` once for
    `getUpdates`, then returns a valid update batch.
  - **Assert:** client retries, returns the updates, and preserves the offset in
    the retried request body.
- **HTTP-boundary idempotency test** —
  `test_an_ambiguous_failure_never_sends_the_same_message_twice`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** callable handler raises
    `httpx.ReadTimeout("...", request=request)` for `sendMessage`.
  - **Assert:** raises `TelegramError`; recorded requests count is 1 (not
    retried, because the server may have delivered it).
- **HTTP-boundary idempotency test** —
  `test_a_connect_error_before_reaching_the_server_is_retried_for_send_message`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** script `httpx.ConnectError` then success for `sendMessage`.
  - **Assert:** retried; final send succeeds; request count proves retry path.
- **HTTP-boundary exhaustion test** —
  `test_giving_up_on_a_server_error_still_names_no_token`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** five 500 responses; logger/sleeper recorder.
  - **Assert:** raised `TelegramError` mentions method and attempts; no token in
    the error or logs.
- **HTTP-boundary scrubbing test** —
  `test_an_error_whose_message_embeds_the_request_url_is_logged_scrubbed`.
  - **Call under test:** `await client.send_message(...)` / `get_updates(...)`.
  - **Setup:** callable handler raises an exception whose text includes
    `str(request.url)` (which contains the token).
  - **Assert:** retry logs and raised error contain no token.
- **HTTP-boundary attempt-limit test** —
  `test_every_call_is_retried_at_most_five_times`.
  - **Call under test:** `await client.send_message(...)`.
  - **Setup:** handler always returns 500.
  - **Assert:** exactly 5 recorded requests, then `TelegramError`.

In `tests/test_bridge.py` (bridge integration tests with `FakeTelegram`; verify
shapes from L4):

- **Bridge integration/logging test** —
  `test_a_terminal_poll_failure_is_logged_and_the_loop_keeps_polling`.
  - **Call under test:** `Bridge.run()` with `FakeTelegram.fail_polls` raising
    `TelegramError` once.
  - **Setup:** logger captures events; later update queued.
  - **Assert:** one `poll_failed` log per terminal failure and later update is
    handled.
- **Bridge integration test** —
  `test_a_failed_delivery_is_not_retried_and_the_loop_survives`.
  - **Call under test:** `Bridge.run()` with `FakeTelegram.fail_sends`
    configured to raise `TelegramError`.
  - **Setup:** one update producing one send failure, then a later update.
  - **Assert:** `FakeTelegram` send attempted once (no bridge-level retry);
    `update_failed` logged; later update still polls/handled. (L7 adds the
    persisted frontier consequence.)
- **Bridge integration test** —
  `test_transport_failure_between_turns_does_not_wedge_the_chat`.
  - **Call under test:** `Bridge.run()` with a send failure between turns.
  - **Setup:** failure then successful update.
  - **Assert:** failure logged and subsequent turns still run.

Also in `tests/test_telegram_adapter.py` (HTTP-boundary `MockTransport` tests):

- **HTTP-boundary error test** —
  `test_transport_errors_never_leak_the_token_even_via_a_request_url`.
  - **Call under test:** `BotApiClient.get_updates`/`send_message` with a
    request-bearing transport error.
  - **Setup:** `MockTransport` handler raising an exception carrying the URL.
  - **Assert:** raised `TelegramError`/retry logs contain no token.
- **HTTP-boundary error test** — `test_api_errors_are_scrubbed_too`.
  - **Call under test:** same methods with an `ok: false` description
    containing the token.
  - **Setup:** `MockTransport` returning the error envelope.
  - **Assert:** raised `TelegramError` scrubs the token.

## Build it

In `BotApiClient`:

- Constructor options: `client`, `logger`, `sleep`, `max_attempts=5`,
  `backoff_base=0.5`, `backoff_cap=30.0`.
- Constants: `_RETRYABLE_STATUS = {429, 500, 502, 503, 504}`,
  `_IDEMPOTENT_METHODS = {"getUpdates"}`,
  `_NOT_DELIVERED = (httpx.ConnectError, httpx.ConnectTimeout,
  httpx.PoolTimeout)`.
- `_call` loops attempts:
  - catch `httpx.TransportError`: if `delivered = not isinstance(exc,
    _NOT_DELIVERED)` and either `delivered and not repeatable` or attempts
    exhausted → raise scrubbed `TelegramError`. Otherwise retry.
  - status in `_RETRYABLE_STATUS`: if exhausted → raise scrubbed error
    mentioning attempts; delay is `_retry_after(...)` for 429 else backoff;
    retry.
  - `not body.get("ok")` → raise scrubbed `TelegramError` (no retry on `ok:
    false` with 200? In the reference, non-retryable status path raises
    immediately; `ok:false` with 200 is treated as an API error. Keep that
    behaviour.)
- `_retry` logs and awaits sleep.
- `_retry_after(response, body)` parse body then header.
- `_describe(body, status)` for error text.
- Keep `base_url` configurable and strip trailing `/`.

In `bridge.py`:

- Remove any retry/try-loop around polls; `_poll` catches `TelegramError`,
  logs once, returns `None`; the caller `continue`s the loop.
- Keep failed `handle_update` from killing the loop: catch the exception in
  `_handle_update_safely`, log `update_failed` with the scrubbed error, and
  keep polling. Do not report it as success; L7 uses that same distinction
  for the persisted frontier.

## Verify

### Automated

`pytest tests/test_transport_robustness.py tests/test_telegram_adapter.py` green.
`MockTransport` runs the complete `BotApiClient` call/retry loop and delivers
the exact `httpx` exception classes; the only thing it does not exercise is a
real socket, which the real-process test in L12 covers.

### Manual / log check

Use a throwaway script that builds `BotApiClient` with a `MockTransport`
handler returning a 500 once then 200, with a token you know, and inspect
stderr:

- `event=http_retry method=sendMessage attempt=1 ...`
- no token in any line.
- Poll loop does not exit or restart.

Optionally run against real Telegram and kill network briefly (e.g. disconnect
Wi-Fi during a poll) — the bridge should log `poll_failed`/`http_retry` and
resume without restart.

## If you get stuck

- `httpx.ReadTimeout` is a `TransportError` but **not** in `_NOT_DELIVERED`;
  that is the distinction that stops duplicate sends.
- Script the same `httpx` exception subclasses production sees:
  `httpx.ConnectError` is in `_NOT_DELIVERED`;
  `httpx.ReadTimeout`/`httpx.RemoteProtocolError` are not. Raising a plain
  `TimeoutError` or `Exception` from the handler bypasses the classification.
- To make an exception whose text contains the token-bearing URL, script a
  callable that raises `httpx.ReadTimeout("...", request=request)` (or embeds
  `str(request.url)` in the message); a plain exception instance has no
  request attached.
- For 429 tests, remember `sleep` is injected: pass a recorder and assert
  recorded delays instead of sleeping.
- If the poll loop starts a new poll before the adapter gives up, check you
  didn't leave a bridge-level retry in place.

## Reference

`92c9064` — `src/sebastian_telegram/{telegram,bridge,main}.py`,
`tests/fake_bot_api.py`, `tests/test_transport_robustness.py`,
`tests/fakes.py` (`RecordingSleeper`). `b46af86` clarifies retry ownership and
removes `allowed_updates`. The reference fake is a real local HTTP server; the
contract above is the same but simulated through `httpx.MockTransport`.
