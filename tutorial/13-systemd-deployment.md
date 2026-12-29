# L13 — systemd unit & deployment

**Depth:** D (operations + unit-level tests)
**Reference:** `d21452e` (#10) — `deploy/systemd/sebastian-telegram.service`,
`deploy/systemd/sebastian-telegram.env`, `deploy/acceptance.sh`,
`deploy/README.md`, `tests/unitfile.py`, `tests/test_systemd_unit.py`

## Why this step

The bridge is useful only if it stays up. This lesson ships the supervision
and proves the contract on the host:

- a **system** unit (not a user unit) so the bridge survives reboots and
  logins/logouts;
- a non-root `pi` user with `HOME=/home/pi` so `~/vault` resolves to
  `/home/pi/vault`;
- `ExecStart` names the console script directly, no shell or wrapper, so the
  main process in `systemctl status` is the bridge itself;
- `Restart=always` + `RestartSec=5` + `StartLimitIntervalSec=0`: a killed
  bridge comes back five seconds later, forever;
- an environment file that carries no secret; the token stays in its `600`
  file;
- `SyslogIdentifier=sebastian-telegram` so bridge `event=` lines are attributable
  in the journal;
- an acceptance script that checks the above, including `kill -9` recovery and
  one interactive post-restart message check.

## Concepts

### System unit vs user unit

A **user unit** (`~/.config/systemd/user/`) runs only while that user's
systemd manager/session exists; it stops when the user logs out and is not
started at boot unless lingering is explicitly enabled. A **system unit**
(`/etc/systemd/system/`) is owned by PID 1, starts at boot, and survives
logouts. The bridge must be reachable all the time, so it is a system unit.

The cost is that system units do not get a login environment: no `HOME`, no
user `XDG_*` variables, and a different environment from your shell. That is
why the unit below sets `User=`, `Group=`, `WorkingDirectory=` and
`Environment=HOME=...` explicitly.

A unit file is INI-like: `[Unit]` for ordering and restart limits, `[Service]`
for process/supervision settings, `[Install]` for `systemctl enable`. After
installing or editing a unit, `systemctl daemon-reload` re-reads it;
`systemctl enable` only creates the dependency symlink, `--now` also starts it.

### The unit file

`deploy/systemd/sebastian-telegram.service`:

```ini
[Unit]
Description=SebastianTelegram bridge for the pi agent
Documentation=https://github.com/omlnaut/SebastianTelegram
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=pi
Group=pi
WorkingDirectory=/home/pi
Environment=HOME=/home/pi
EnvironmentFile=/etc/sebastian-telegram/env
ExecStart=/home/pi/.local/bin/sebastian-telegram
Restart=always
RestartSec=5
TimeoutStopSec=15
SyslogIdentifier=sebastian-telegram
StandardOutput=journal
StandardError=journal
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
```

Why each piece:

- `Type=simple`: the console script runs in the foreground (asyncio loop); no
  forking or pidfile.
- `StartLimitIntervalSec=0`: never rate-limit restarts. By default systemd
  stops restarting a service that crashes too often in a burst window (start
  limit). For a bot that is the only way to reach the agent, giving up is worse
  than backing off; this disables the limit. Combined with `Restart=always` and
  `RestartSec=5`, a crashed or killed bridge comes back five seconds later,
  forever, without spinning a CPU crash loop.
- `ExecStart` absolute path to the console script. Provisioning must install
  the package as `pi` (e.g. `pip install --user`) so that script exists. If you
  put a shell there (`bash -c ...`), the main process is `bash` and signals /
  journal identifier / `kill -9` checks get muddied.
- `EnvironmentFile` is read by systemd and passed as environment variables; it
  contains no token.
- `Environment=HOME=/home/pi` explicitly because systemd does not set `HOME`
  for system services by default, and `~/vault` plus XDG defaults depend on it.
- `TimeoutStopSec=15` gives the normal shutdown path (SIGTERM, cancel tasks,
  flush state) time to finish before systemd SIGKILLs the cgroup. Systemd
  kills the whole service cgroup, so tool subprocesses started by a turn do not
  leak past a stopped unit.
- `StandardOutput/StandardError=journal` matches the bridge's stderr `key=value`
  logging; `SyslogIdentifier` sets the journal tag.
- `NoNewPrivileges=yes` is a cheap hardening baseline: the service cannot gain
  privileges through setuid/setgid binaries or file capabilities.

### The environment file

`deploy/systemd/sebastian-telegram.env`, installed to
`/etc/sebastian-telegram/env` (not secret):

```text
SEBASTIAN_TELEGRAM_ALLOWLIST=0
SEBASTIAN_TELEGRAM_TOKEN_FILE=/home/pi/.config/sebastian-telegram/token
SEBASTIAN_TELEGRAM_STATE_DIR=/home/pi/.local/state/sebastian-telegram
SEBASTIAN_TELEGRAM_VAULT_DIR=/home/pi/vault
SEBASTIAN_TELEGRAM_PI_BIN=/home/pi/.local/bin/pi
# SEBASTIAN_TELEGRAM_POLL_TIMEOUT=30
# SEBASTIAN_TELEGRAM_API_BASE_URL=https://api.telegram.org
```

- `ALLOWLIST=0` is a valid chat ID matching no chat, so a fresh install answers
  nobody until the operator sets their own ID. Do not leave it empty (startup
  would fail).
- Commented poll timeout / base URL because defaults are right on the host.
- Every variable set here must be one `load_config` actually reads (the unit
  test checks this).
- No secret values. Only the token *path*.

### Provisioning (belongs to the runtime ticket, not this repo)

```bash
install -Dm644 deploy/systemd/sebastian-telegram.service /etc/systemd/system/sebastian-telegram.service
install -Dm644 deploy/systemd/sebastian-telegram.env     /etc/sebastian-telegram/env
# edit /etc/sebastian-telegram/env: set SEBASTIAN_TELEGRAM_ALLOWLIST
systemctl daemon-reload
systemctl enable --now sebastian-telegram.service
```

Document these steps in `deploy/README.md` along with the installed paths, the
`pip install --user` expectation for `/home/pi/.local/bin/sebastian-telegram`,
and the acceptance instructions.

### Acceptance script

`deploy/acceptance.sh` (`set -euo pipefail`), run as `sudo` on the host. It is
not a unit test; it proves the deployed contract against the real systemd,
journal and process table (which the pytest suite cannot). Each check maps to
one promise: real entrypoint, non-root user/home, no token in journal, and
kill -9 recovery.

1. `systemctl is-active --quiet` the unit.
2. Read `MainPID` via `systemctl show -p MainPID --value`; check it is a
   positive pid; check `ps -o comm=` is not a shell (`sh|bash|dash|zsh`); show
   the resolved exe. (Main process is the real entrypoint.)
3. Check `systemctl show -p User --value` is `pi`, `WorkingDirectory` is
   `/home/pi`, and `Environment` contains `HOME=/home/pi`.
4. Read the last 500 journal lines (`journalctl -u ... -n 500 -o cat`); require
   at least one `event=` line; read the token from the token file named in the
   env file if readable and require the journal does **not** contain it.
   (Never print the token or pass it as an argument.)
5. `kill -9` the main pid; poll up to 10 s for a new live `MainPID` differing
   from the old one and `is-active`; fail if not back.
6. Interactive final check: print instructions, `read -r -p` waiting for the
   operator to confirm they sent a Telegram message after the restart and got
   an answer.

Use `pass "ok: ..."` / `fail "FAIL: ..."` helpers. Keep `set -e` safe around
`grep`/`journalctl` (append `|| true` where an empty result is an assertion
failure, not a crash).

### Testing non-production systemd behaviour without systemd

`tests/unitfile.py` parses the shipped unit with `configparser` (careful:
systemd units are INI-like, but `configparser` can read sections/keys; if a
key is repeated or malformed, switch to a small manual parser). Expose
`ROOT` and `read_unit()` returning sections as dicts. The static unit/env
checks, the optional `systemd-analyze verify` check, the shell syntax check,
and the L12 restart-budget update are listed with their setups and assertions
under “Write these failing tests first” below.

## Write these failing tests first

### Create the test helper structure first

This lesson's integration target is the shipped systemd unit and environment
file; those files are deliberately absent until “Build it”, so the unit tests
should fail on their missing content rather than on missing Python imports. The
only new code structure to stub before writing tests is the parser helper:

`tests/unitfile.py`:

```python
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def read_unit() -> dict[str, dict[str, str]]:
    """Parse deploy/systemd/sebastian-telegram.service into section -> key/value."""
    raise NotImplementedError
```

The shipped files under test (create them only in “Build it”):

- `deploy/systemd/sebastian-telegram.service`
- `deploy/systemd/sebastian-telegram.env`
- `deploy/acceptance.sh` (executable, bash syntax)
- `deploy/README.md`

For the `systemd-analyze` test, decide whether it skips or runs on your host;
the reference skips cleanly if the tool or environment isn't suitable.

### Tests

Each entry names the test type/seam, the call under test, its setup, and the
assertions:

In `tests/test_systemd_unit.py` (static/systemd-config tests reading shipped
files and `pyproject.toml`; no service is started):

- **Static unit-file test** —
  `test_the_unit_runs_the_real_entrypoint_without_a_shell_wrapper`.
  - **Call under test:** `read_unit()` from `tests/unitfile.py`.
  - **Setup:** shipped `deploy/systemd/sebastian-telegram.service`.
  - **Assert:** `[Service] ExecStart` is an absolute path with no shell
    (`sh|bash|...`) wrapper and under `/home/pi/.local/bin/`.
- **Static cross-file test** —
  `test_the_entrypoint_matches_the_console_script_pyproject_declares`.
  - **Call under test:** `read_unit()` + `tomllib.load(pyproject.toml)`.
  - **Setup:** shipped unit and repo `pyproject.toml`.
  - **Assert:** pyproject console script is `sebastian-telegram =
    "sebastian_telegram.main:cli"`; unit `ExecStart` basename is
    `sebastian-telegram` and path is `~/.local/bin/<script>`.
- **Static supervision test** —
  `test_the_unit_restarts_always_without_a_start_limit`.
  - **Call under test:** `read_unit()`.
  - **Setup:** shipped unit.
  - **Assert:** `Restart=always`, `RestartSec=5` (numeric and `<= 10`),
    `StartLimitIntervalSec=0`, and `TimeoutStopSec` present.
- **Static identity test** —
  `test_the_unit_runs_as_the_non_root_pi_user_in_the_pi_home`.
  - **Call under test:** `read_unit()`.
  - **Setup:** shipped unit.
  - **Assert:** `User=pi`, `Group=pi`, `WorkingDirectory=/home/pi`, and
    `Environment` contains `HOME=/home/pi`.
- **Static logging test** — `test_the_journal_identifier_is_stable_and_explicit`.
  - **Call under test:** `read_unit()`.
  - **Setup:** shipped unit.
  - **Assert:** `SyslogIdentifier=sebastian-telegram`; stdout/stderr are
    `journal`.
- **Static environment wiring test** —
  `test_the_unit_reads_the_shipped_environment_file`.
  - **Call under test:** `read_unit()`.
  - **Setup:** shipped unit.
  - **Assert:** `EnvironmentFile=/etc/sebastian-telegram/env`.
- **Static env-file test** —
  `test_the_environment_file_sets_token_path_allowlist_and_paths`.
  - **Call under test:** parse `deploy/systemd/sebastian-telegram.env` (inline
    in the test).
  - **Setup:** shipped env file.
  - **Assert:** sets allowlist, token file, state dir, vault dir, and pi bin.
- **Static env-file/config contract test** —
  `test_the_environment_file_only_sets_variables_the_config_reads`.
  - **Call under test:** parse shipped env file + inspect known config names in
    `config.py`.
  - **Setup:** shipped env file and repo config source.
  - **Assert:** every key is one of the known `SEBASTIAN_TELEGRAM_*` names from
    `config.py`.
- **Static secret audit test** —
  `test_the_environment_file_has_no_token_in_it`.
  - **Call under test:** parse shipped env file.
  - **Setup:** shipped env file.
  - **Assert:** no value looks like a bot token (`digits:chars`) and no key
    contains `TOKEN` except `..._TOKEN_FILE` pointing at a path.
- **Startup seam test (`load_config`)** —
  `test_the_shipped_environment_file_boots_a_valid_configuration`.
  - **Call under test:** `load_config(env=...)`.
  - **Setup:** values from shipped env file with `HOME` substituted to a
    `tmp_path` and a temp token file mode `600`.
  - **Assert:** returns a valid `Config` with no `ConfigError`.
- **Optional external-tool test** — `test_systemd_accepts_the_unit_file`.
  - **Call under test:** subprocess `systemd-analyze verify` on the shipped
    unit (skip cleanly if binary/host prerequisites are unavailable).
  - **Setup:** shipped unit file.
  - **Assert:** command exits 0 (or test is skipped for environment reasons).
- **Shell script test** —
  `test_the_acceptance_script_is_runnable_and_valid_bash`.
  - **Call under test:** inspect file mode/shebang and run `bash -n
    deploy/acceptance.sh`.
  - **Setup:** shipped acceptance script.
  - **Assert:** has shebang, executable bits set (`mode & 0o111`), and
    `bash -n` exits 0.

In `tests/test_service_restart.py` (update the L12 real-process restart test):

- **Real-process restart contract test** — the existing
  `test_a_sigkilled_bridge_is_back_within_ten_seconds_and_answers_the_next_message`.
  - **Call under test:** its restart delay / restart-budget assertion.
  - **Setup:** read `RestartSec` from the shipped unit via `tests/unitfile.py`.
  - **Assert:** the unit's `RestartSec <= ACCEPTANCE_SECONDS` (10 s), and sleep
    that long between kill and restart instead of a hardcoded 5 s.

Before writing the unit, verify the test fails for the right reason: unit file
missing. Then create the files in “Build it”.

## Build it

- `deploy/systemd/sebastian-telegram.service` with the directives above.
- `deploy/systemd/sebastian-telegram.env` with the non-secret variables.
- `deploy/acceptance.sh`, executable, bash syntax valid.
- `deploy/README.md` documenting what ships, how it is installed, the
  provisioning expectations (package installed as `pi`, `pi` binary in
  `/home/pi/.local/bin`, vault at `/home/pi/vault`, token file `600` at
  `/home/pi/.config/sebastian-telegram/token`, state dir under
  `/home/pi/.local/state/sebastian-telegram`), and how to run acceptance.
- `tests/unitfile.py` helper and `tests/test_systemd_unit.py`.
- Update restart test to use the unit's `RestartSec`.

## Verify

### Automated

`pytest tests/test_systemd_unit.py tests/test_service_restart.py` green.
`bash -n deploy/acceptance.sh` green.

### On the real host (optional but recommended)

Prerequisites on the host: user `pi`, `pi` installed for that user, package
installed (`sudo -u pi pip install --user` or your provisioning method so
`/home/pi/.local/bin/sebastian-telegram` exists), a real token file at
`/home/pi/.config/sebastian-telegram/token` mode `600`, and an allowlisted chat
ID. Then:

```bash
sudo install -Dm644 deploy/systemd/sebastian-telegram.service /etc/systemd/system/sebastian-telegram.service
sudo install -Dm644 deploy/systemd/sebastian-telegram.env /etc/sebastian-telegram/env
# edit the allowlist in /etc/sebastian-telegram/env
sudo systemctl daemon-reload
sudo systemctl enable --now sebastian-telegram.service
systemctl status sebastian-telegram.service
journalctl -u sebastian-telegram -f
sudo deploy/acceptance.sh
```

Watch for:

- `MainPID` is the Python entrypoint, not a shell.
- `User=pi`, `WorkingDirectory=/home/pi`, `HOME=/home/pi`.
- Journal shows `event=turn_start` etc. and no token.
- `kill -9` followed by a new PID within 10 s.
- Send a Telegram message immediately after the restart and get an answer.
- Disable/stop with `systemctl disable --now` when done, and remove the
  installed unit/env if you want a clean host.

## If you get stuck

- Unit parse issues: `configparser` treats `:` and `=` as delimiters and may
  choke on `Environment=KEY=value` (only splits on the first delimiter). A
  small line-based parser may be simpler and more faithful for tests.
- `systemd-analyze verify` complains about missing `/home/pi/.local/bin/...`
  or user `pi` on a dev box: that's why the reference skips it when not on a
  real systemd host or when prerequisites are absent. Don't let the test be
  environment-dependent.
- Service starts then exits: check `HOME` is set in the unit (systemd does not
  set it), and `ExecStart` points at an installed console script.
- `acceptance.sh` fails on token grep because the token file is unreadable to
  `sudo`? You run it as root, so it's readable; but if unset/nonexistent, the
  script skips the token check gracefully.
- `grep` exits 1 under `set -e`: wrap or `|| true` and assert explicitly.

## Reference

`d21452e` — `deploy/systemd/*`, `deploy/acceptance.sh`, `deploy/README.md`,
`tests/unitfile.py`, `tests/test_systemd_unit.py`,
`tests/test_service_restart.py`.
