# Glossary

Terms used throughout the tutorial and the reference implementation.

## Conversation model

- **Bridge** — the Python service. Long-polls Telegram, enforces the allowlist,
  schedules turns, and replies.
- **Chat** — a Telegram chat ID (`chat_id`). The unit of session policy and
  queueing. One chat has one session and one FIFO queue.
- **Update** — one item delivered by Telegram's `getUpdates`. The bridge's port
  model starts with `update_id`, `chat_id`, `message_id`, and `text` (L1);
  Lesson 4 adds `from_bot` when bot-sender filtering needs it.
- **Message** — a user's inbound text, or the bridge's answer to it.
- **Turn** — one `pi` subprocess run for one prompt on one session.
- **Session** — `pi`'s working context, named by `--session-id`. Default name is
  `tg-<chat_id>`; after `/new` it is `tg-<chat_id>-<n>`. Sessions are scoped to
  `cwd`, so the bridge runs `pi` from `~/vault`.
- **Generation** — the `n` in `tg-<chat_id>-<n>`. It is persisted and only ever
  increases, so a session name is never reused after a restart.
- **Prompt** — the text handed to `pi`. A directly picked-up message is sent
  verbatim; a queued one is framed as `(sent while you were working: <text>)`.

## Reading and handling updates

- **Long poll** — `getUpdates` with a timeout that holds the connection open
  until an update arrives or the timeout expires.
- **Offset** — the `update_id` to ask Telegram from next. Used both in-memory
  and persisted.
- **Frontier** — the persisted `offset`: the first update not yet fully
  handled. Updates before it will never be re-delivered; updates at or after it
  may be re-delivered after a restart.
- **Backlog** — updates Telegram already holds before the bridge's first ever
  start. The bridge drains and discards this once (using a zero-timeout poll)
  so old messages are not answered on install.
- **Unhandled update** — an update whose handling raised (failed turn, failed
  delivery). It stays at or above the frontier so a restart re-delivers it,
  while the chat's queue keeps draining.
- **Out-of-band command** — a command handled immediately, never queued behind
  work: `/stop`, `/status`.
- **In-FIFO command** — a control marker placed in the chat's queue so it takes
  effect at arrival order: `/new`.
- **Control marker** — the queue entry representing `/new`; not a message and
  not counted in queue depth.

## Queue and reactions

- **Scheduler** — the component owning one `_ChatWorker` per chat, the FIFO,
  and the reaction rule.
- **Worker** — the single task draining one chat's FIFO, one item at a time.
  This is the structural guarantee that a session never has two `pi` processes.
- **Busy** — a chat has a running turn or waiting messages at the moment a new
  message arrives. A busy chat's new message is marked queued.
- **Queued message** — a message that arrived while its chat was busy; marked
  ⏳ on enqueue, 👀 when it starts, and framed for the agent.
- **Reaction marking** — best-effort `setMessageReaction`: ⏳ queued, 👀 picked
  up. A failed reaction is logged and never blocks the turn.
- **Graceful stop** — SIGTERM to the turn's whole process group, waiting
  `STOP_GRACE_SECONDS` (5 s), then SIGKILL to the group. `/stop` keeps the
  queue.

## Answer delivery

- **Delivery** — posting the final answer. Plain `sendMessage` up to 3 500
  characters; above that, a `sendDocument` `.md` file whose bytes equal the
  exact UTF-8 of the text, named `tg-<chat_id>-<UTC stamp>.md`.
- **Truncation** — `pi` stopped with `stopReason=length`. The partial text is
  still delivered, with an explicit warning appended.
- **Failure notice** — a short scrubbed message naming the exit code,
  stop reason and the tail of stderr, delivered instead of the answer.
- **`(no output)`** — the answer text when a successful turn produced no text.

## External protocol vocabulary

- **Event stream** — `pi --mode json` writes one JSON object per line
  (JSONL). The bridge reads `message_end` (last assistant text and
  `stopReason`) and `agent_settled` (`aborted`).
- **`stopReason`** — `stop`, `length`, `error`, `aborted`, `toolUse`, or
  `pending` inside `pi`'s events. Only the final assistant `message_end`
  matters.
- **Reaction** — a Telegram emoji reaction, sent via `setMessageReaction`.
- **Idempotent / repeatable call** — a Bot API method safe to retry after an
  unknown outcome: `getUpdates`, `setMessageReaction`. Not `sendMessage` or
  `sendDocument`.

## Code structure

- **Port** — the small `Protocol` the bridge core depends on: `Telegram`, `Pi`,
  `Clock`.
- **Adapter** — the real implementation of a port: `BotApiClient`,
  `SubprocessPi`, `SystemClock`, `StateStore`.
- **Composition root** — `build_service` in `main.py`, the one place where real
  adapters and config are wired together. Tests reuse it with fakes.
- **Secret** — a wrapper around the bot token that refuses to render itself and
  provides `scrub` / `scrub_exception` helpers.
- **Token file** — the `0600` file holding the bot token, named by
  `SEBASTIAN_TELEGRAM_TOKEN_FILE`. Never argv, never env, never a log line.
- **Allowlist** — comma-separated chat IDs from
  `SEBASTIAN_TELEGRAM_ALLOWLIST`. Unknown chats are dropped silently.
- **`ConfigError`** — startup misconfiguration; the service refuses to start
  before polling and `cli()` exits 1 with a clear message.
- **`TelegramError`** — a Bot API call failed; its message is already scrubbed
  of the token.
- **State file** — the private (`0600`) JSON file holding the persisted frontier
  (`offset`) and chat-to-session mapping, written atomically.

## Deployment

- **System unit** — the systemd unit under `/etc/systemd/system/`, running as
  user `pi` with `HOME=/home/pi` so the bridge survives reboots and logouts.
- **Restart contract** — `Restart=always`, `RestartSec=5`,
  `StartLimitIntervalSec=0`: a killed bridge comes back forever.
- **Journal identifier** — `SyslogIdentifier=sebastian-telegram`, so bridge log
  lines are attributable in `journalctl -u sebastian-telegram`.
- **Acceptance script** — `deploy/acceptance.sh`, the on-host checks: real
  entrypoint as main process, `User=pi`, `HOME`, `WorkingDirectory`, bridge
  `event=` lines without the token, and `kill -9` recovery.
