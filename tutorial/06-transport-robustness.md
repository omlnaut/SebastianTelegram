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

- **Repeatable methods** (`getUpdates`, `setMessageReaction`) may be retried
  on any transport failure.
- **Non-repeatable methods** (`sendMessage`, `sendDocument`) are retried only
  in cases 1 and 2. On an unknown outcome they **fail** (raise
  `TelegramError`) rather than risk a duplicate message. A failed delivery
  leaves the update unhandled (L7).

This is why retries live in the adapter, once: if the bridge retried
`sendMessage` too, ownership would be split and duplicates more likely.

### Poll loop ownership of retries

- The adapter owns retry policy. The bridge does **no** retrying: a terminal
  `TelegramError` from `get_updates` is logged once as `poll_failed` and the
  loop polls again. During backlog discard, a failed poll simply continues the
  drain loop.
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

Keep the `httpx.MockTransport` handlers from L1 inline in the tests; no
server is needed. The retry tests just need a handler that replays a scripted
sequence of outcomes and records every request. A small local helper in
`tests/test_transport_robustness.py` is enough:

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

Wire `BotApiClient` with an `httpx.AsyncClient(transport=httpx.MockTransport(...))`
and a `RecordingSleeper` so no test actually waits. Tests
in `tests/test_transport_robustness.py`:

- `test_a_500_twice_then_200_sends_exactly_one_message_and_logs_the_retries`
  — script two 500s then 200; call `send_message`; assert one successful
  result, request count 3, sleeper delays `[0.5, 1.0]`, and two `http_retry`
  lines with method/attempt/delay/status, no token.
- `test_a_429_carrying_retry_after_three_waits_three_seconds_first` — first
  response 429 with `parameters.retry_after=3`, then 200; sleeper delays start
  with `3.0`, then next backoff if more attempts.
- `test_a_429_without_body_retry_after_uses_the_retry_after_header` — header
  fallback.
- `test_a_connection_reset_mid_poll_resumes_polling` — script a handler that
  raises `httpx.RemoteProtocolError` for `getUpdates`, then valid updates; the
  client retries and returns the updates; offsets are preserved.
- `test_an_ambiguous_failure_never_sends_the_same_message_twice` — script a
  callable that raises `httpx.ReadTimeout("...", request=request)` for
  `sendMessage` (request reached the server, response never arrived);
  `send_message` raises `TelegramError` and the fake saw one request, not two.
- `test_a_connect_error_before_reaching_the_server_is_retried_for_send_message`
  — script `httpx.ConnectError` for `sendMessage`: retried up to attempts
  (proves case 1 is distinguishable from case 3).
- `test_giving_up_on_a_server_error_still_names_no_token` — five 500s; raised
  `TelegramError` mentions method and attempts, no token.
- `test_an_error_whose_message_embeds_the_request_url_is_logged_scrubbed` — a
  callable that raises an exception whose text includes `str(request.url)`:
  retry logs / raised error contain no token.
- `test_every_call_is_retried_at_most_five_times` — a 500-only script gets 5
  requests.

In `tests/test_bridge.py` (some already from L4; verify shapes):

- `test_a_terminal_poll_failure_is_logged_and_the_loop_keeps_polling`.
- `test_a_failed_delivery_is_not_retried_and_leaves_the_update_unhandled` —
  `FakeTelegram.fail_sends` raises `TelegramError`; the bridge attempts the
  send once (no bridge-level retry); the update's failure is not turned into
  a success (L7 adds the persisted frontier consequence).
- `test_transport_failure_between_turns_does_not_wedge_the_chat`.

Also in `test_telegram_adapter.py`:

- `test_transport_errors_never_leak_the_token_even_via_a_request_url`.
- `test_api_errors_are_scrubbed_too`.

## Build it

In `BotApiClient`:

- Constructor options: `client`, `logger`, `sleep`, `max_attempts=5`,
  `backoff_base=0.5`, `backoff_cap=30.0`.
- Constants: `_RETRYABLE_STATUS = {429, 500, 502, 503, 504}`,
  `_IDEMPOTENT_METHODS = {"getUpdates", "setMessageReaction"}`,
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
  logs once, returns `None`; the caller `continue`s the loop. (L7 adds the
  backlog drain, which also continues on a terminal poll failure.)
- Let failed `handle_update` propagate up so the frontier logic can mark the
  update unhandled (implemented in L7; for now log `update_failed` and keep the
  loop alive).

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
