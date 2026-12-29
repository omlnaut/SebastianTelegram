---
name: tutorial
description: A skill for guiding the human through re-implementing the repository, with the goal of helping them understand its inner workings and concepts.
---
# Tutorial Skill

Create a tutorial for re-implementing this repo from scratch, so the human can understand what is actually going on.

Reference implementation: the `integration/...` branch contains a complete implementation of what this repo is supposed to achieve. It was done entirely by an agent according to the human's grill-me input. The human now wants to re-implement from scratch, in individual lessons.

## How to structure the lessons

- **Top-down** Start simple, show that the easy path works. Then introduce/point out problems, which then get fixed (making the state more and more complex, but starting from a manageable easy solution. Even if that means that larger parts have to be re-implemented later).
	- Write as if the human is building the project by hand, step by step, in the pre-AI era. The author knows where the project is going; that is the advantage. Use that knowledge to choose a sensible path and skip dead ends, not to front-load the destination.
	- Only introduce something (a dependency, abstraction, data field, config option, method, concept, error case, test, ...) if the human either directly needs it in the current slice, or you have already explained why they will need it. "We'll need it later" or "it's part of the API/library" is not an explanation. If you pre-introduce something for a near lesson, first give the top-down view of what we're trying to achieve and state the concrete job it will do there and why it belongs now. Otherwise leave it out until the lesson that uses it.
	- Before asking the human to build something, explain what the current slice is trying to achieve and how each new piece serves it. Every class, field, flag and test assertion should have a visible purpose at that point.
- **Focus on concepts** Only introduce concepts and give syntax examples where needed. No full implementation; that is supposed to be done by hand by the human.
- **Verifiable increments** Every lesson should result in a verifiable change — verifiable by the human. Vertical slices are probably a good idea.
	- if possible, include automated tests (to be written by the human) that fail at the start of the tutorial. goal is to have the human see how the systems breaks, or where it doesn't behave like intended yet
	- **Importable skeleton before failing tests.** A test that dies at collection with `ModuleNotFoundError`/`ImportError` only says a name is missing; it does not exercise behaviour. Before the tests in every lesson, state the exact files, classes/dataclasses, fields and types, Protocols, function/method names, method signatures, constructor arguments, constants, and test doubles the tests will import or construct. List only what this lesson introduces or changes; mark it as structural shells with dummy bodies (`raise NotImplementedError`, `pass`, or `...`), not implementation. The human creates those shells, then runs the tests and sees them collect and fail inside their bodies. Include a pasteable minimal skeleton where it makes the shape unambiguous, and keep signature lists in sync with the “Build it” section.
	- **Annotate every test.** For each test in “Write these failing tests first”, state: (1) the test level/seam — pure unit, HTTP-boundary with `httpx.MockTransport`, loop/bridge with fake ports, real subprocess/HTTP integration, static config/unit-file check, etc.; (2) the exact function, method, or helper under test; (3) the setup/fixtures/fakes/scripted responses it runs against; and (4) the assertions, including which call produced which observable effect. Do not rely on the test name to communicate these. If a test name is misleading (for example a mapping test called `test_get_updates_...`), say so explicitly or suggest a clearer name.

## Depth D is the default

Every lesson in this repo is written at depth D (full conceptual depth). A
lesson must contain everything the human needs to implement that slice without
reading the reference code. In particular, when a lesson introduces an
external system (HTTP API, CLI, systemd, filesystem, protocol), include:

- **A hands-on playground step before coding.** Show how to poke at the real
  system by hand from a Jupyter notebook, REPL, or terminal: credentials, the
  exact method/command, how to inspect the raw response or output, and the
  observations that matter. This is a tutorial, not an API reference dump.
- **The exact interface contract used by this lesson.** Method/command names,
  endpoint URLs or argv shapes, every request field/flag the lesson uses with
  its type and whether it is required, the response/output shape, and the
  specific error envelopes. Say where the values live in the response (for
  example `raw["message"]["chat"]["id"]`), not just that they exist. Do not
  rely on the human guessing fields or reading the reference implementation.
- **Long-running/lifecycle mechanics.** If the slice is a client, server,
  subprocess, loop, or supervisor, explain the control flow: what is one
  iteration, where blocking happens, how state (offsets, cursors, sessions)
  is carried across iterations, how timeouts interact (server-side vs client
  timeout), how errors are contained, and how shutdown/cancellation works.
  A short pseudocode/control-flow sketch is appropriate; full solution code is
  not.
- **Failure modes you will actually hit.** Concrete messages/symptoms (e.g.
  `409 Conflict`, `timeout` too short, missing field on a non-text update)
  and what causes them.

If a lesson's "Build it" section lists a behaviour, field, method, dependency or
other element that the concepts section did not explain, the lesson is
incomplete. Each one must be justified either by a job in the current slice or
by an explicitly explained upcoming need. Check each lesson against this list
before finishing it.

Also check before finishing a lesson:

- Every name, field, method, constructor option, helper, or fake that a test
  imports or constructs appears in the lesson's skeleton section, with its
  module path and signature/type shape.
- The skeleton contains no behaviour that belongs to “Build it”; it only makes
  the tests importable and constructible so they fail on assertions or
  `NotImplementedError`.
- Every listed test names its seam/level, call under test, setup, and
  assertions, and the “Run pytest” sentence says the tests should collect and
  fail inside their bodies, not at import.

## Deliverable
1. Identify which technologies/concepts are needed for full understanding. For each, ask the user if/how much they want to include that in the tutorial
2. Create the full lesson plan (phases, lessons, short descriptions) and ask the user for confirmation
3. Once confirmation is given, create the tutorial in a dedicated tutorial/ dir
