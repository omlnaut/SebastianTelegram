# Re-implementing SebastianTelegram from scratch

This tutorial walks you through rebuilding the Telegram bridge for the `pi`
agent, one vertical slice at a time. You write every line of the
implementation and its tests; these lessons give you the problems to solve,
the concepts behind the solution, the boundaries of the interface, and how to
verify that the slice works.

The finished reference lives on the `integration/telegram-bridge` branch. You
may consult it, but only after you have attempted a lesson's tests and
implementation yourself. Full solution code is deliberately not included
here.

## How to use this tutorial

Each lesson has the same shape:

1. **Why this step** — the problem the slice solves and what it changes.
2. **Before coding: explore the external system** — when a lesson introduces
   an external API, CLI or service, you first poke at it by hand (notebook,
   REPL or terminal) to see the real method names, request fields, responses
   and timing before writing code.
3. **Concepts in depth** — the external protocol, failure mode or design idea
   you need, including the exact signatures/fields the lesson uses and the
   edge cases and trade-offs behind it. For long-running clients this includes
   how the loop, timeouts, offsets/state and shutdown actually work. Syntax
   examples appear only where they help.
4. **Write these failing tests first** — first create the lesson's importable
   skeleton: the exact files, classes/fields, function/method signatures and
   test doubles the tests import or construct, with dummy bodies only. Then
   write the pytest tests. Each listed test names its test level/seam (pure
   unit, HTTP boundary, fake-port loop, real process, static file check), the
   call under test, the setup, and the assertions. Run pytest and watch the
   tests collect and fail inside their bodies for the right reason, not at
   import.
5. **Build it** — the interfaces and rules the implementation must honour, not
   the code.
6. **Verify** — automated checks plus, where useful, a live check against the
   real external system (a real Telegram bot, real `pi` in `~/vault`, real
   systemd on the host).
7. **If you get stuck** — hints, then pointers to the reference files/commits.

The path is deliberately top-down. Lesson 1 builds the simplest Telegram
listener and lets you *see* the token leak through an error or log line before
Lesson 2 teaches safe startup. Later lessons expose the limits of the simple
versions and replace them: transport failures, lost state on restart,
concurrent messages, commands, and finally supervision.

Testing is cross-cutting: every lesson adds the test technique the slice needs
— fakes at the ports, a local fake Bot API over real HTTP, a fake `pi`
executable driven by JSONL fixtures, gated fakes for concurrency races, and a
real-process restart test. Lesson 14 is an adversarial audit of the whole
contract.

**Prerequisite:** comfortable Python 3.12 and `async`/`await`. Packaging,
`asyncio` mechanics, `Protocol` classes and dataclasses are explained as they
become relevant.

## Prerequisites on the machine

- Python 3.12+, a virtualenv, and `pip`.
- Optional for live checks:
  - a Telegram bot token and a chat you can message (the tutorial moves the
    token from an environment variable to a `600` file in Lesson 2),
  - `pi` installed and a `~/vault` directory with a configured provider,
  - a host with systemd if you want to run the deployment lesson for real.

## The lesson map

### Phase 0 — Groundwork

| Lesson | Depth | Reference |
|---|---|---|
| [L0. Project skeleton & dev loop](00-project-skeleton.md) | D | `fe8708f` (`pyproject.toml`, `.gitignore`) |

### Phase 1 — Walking skeleton (one message → one `pi` turn → one answer)

| Lesson | Depth | Reference |
|---|---|---|
| [L1. Talking to Telegram (naive listener)](01-talking-to-telegram.md) | D | `fe8708f` (`telegram.py`) |
| [L2. Safe startup: config, secrets, logging](02-safe-startup-config-secrets-logging.md) | D | `fe8708f` (`config.py`, `secret.py`, `log.py`) |
| [L3. Spawning `pi` and reading its stream](03-spawning-pi.md) | D | `fe8708f` (`pi.py`), `e78471b` |
| [L4. Bridge core & composition root](04-bridge-core.md) | D | `fe8708f` (`bridge.py`, `main.py`, `clock.py`) |

### Phase 2 — Honest answers & resilience

| Lesson | Depth | Reference |
|---|---|---|
| [L5. Delivery and failure semantics](05-delivery-and-failures.md) | D | `e78471b` (#4) |
| [L6. Transport robustness](06-transport-robustness.md) | D | `92c9064` (#3) |
| [L7. State across restarts](07-state-across-restarts.md) | D | `3c2c954` (#5), `b46af86` |

### Phase 3 — Concurrency & commands

| Lesson | Depth | Reference |
|---|---|---|
| [L8. One worker per chat](08-per-chat-queue.md) | D | `0e1dadc` (#6) |
| [L9. `/new` at its FIFO position](09-new-command.md) | D | `8203865` (#9) |
| [L10. `/stop` out of band](10-stop-command.md) | D | `fff7536` (#7), `b46af86` |
| [L11. `/status` out of band](11-status-command.md) | D | `d998c8f` (#8) |

### Phase 4 — Running as a service

| Lesson | Depth | Reference |
|---|---|---|
| [L12. Real-process restart test & startup seam](12-real-process-restart-test.md) | D (testing) | `d21452e` (#10), `b46af86` |
| [L13. systemd unit & deployment](13-systemd-deployment.md) | D | `d21452e` (#10) |
| [L14. Contract audit & hardening](14-contract-audit-hardening.md) | D | `b46af86` |

## Reference reading

- [`GLOSSARY.md`](GLOSSARY.md) — the project's vocabulary (turn, session,
  frontier, generation, queued marker, out-of-band command, …).
- `scratch/Decision - Telegram bridge shape.md` and
  `scratch/Task - Build the Telegram bridge.md` — the original design decision
  and scope, including rejected alternatives.
- Reference implementation and tests:
  `git show integration/telegram-bridge:<path>` or
  `git log --oneline integration/telegram-bridge`.

## Cross-lesson contract

The final system keeps these promises. Later lessons add the mechanism; early
lessons may only fake or defer it:

- One `pi` subprocess per turn, `cwd=~/vault`, session id `tg-<chat>` or
  `tg-<chat>-<generation>`, one session per chat.
- Never two `pi` processes on one session id.
- Unknown chats are ignored silently; bot messages, non-text and empty text are
  ignored.
- A message gets one answer: plain text up to 3 500 chars, exact UTF-8 `.md`
  document beyond that.
- `/new`, `/stop`, `/status` work with or without an `@botname` suffix.
- The bot token never appears in argv, child environment, logs, exception
  text or config repr.
- Transport failures never send the same message twice.
- State survives restarts; queued in-memory work does not.

# Open points
- move to poetry/uv
- consider docker deployment
- health check in homeassistant