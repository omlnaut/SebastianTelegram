# L0 — Project skeleton & dev loop

**Depth:** B (packaging/Python architecture is mentioned, not taught)
**Reference:** `fe8708f` — `pyproject.toml`, `.gitignore`, package layout

## Why this step

Before any Telegram or `pi` work, get a package you can install, import, run,
and test with one command. Every later lesson ends with a failing test that you
turn green.

## Concepts

- **`src/` layout.** Source lives in `src/sebastian_telegram/`, tests in
  `tests/`. This keeps imports honest: the package must be installed (editable)
  or on `pythonpath`, so you test the installed package rather than the current
  directory.
- **Console script.** `pyproject.toml` declares an entrypoint:

  ```toml
  [project.scripts]
  sebastian-telegram = "sebastian_telegram.main:cli"
  ```

  The systemd unit later calls this script directly, so the process `systemctl
  status` shows is the bridge, not a shell.
- **Dependencies.** The runtime needs `httpx` for the Bot API. Dev needs
  `pytest` and `pytest-asyncio`.
- **Pytest configuration.** Put test discovery and asyncio mode in
  `[tool.pytest.ini_options]` so plain `pytest` works:

  ```toml
  [tool.pytest.ini_options]
  testpaths = ["tests"]
  pythonpath = ["src"]
  asyncio_mode = "auto"
  ```

- **Module entry.** `__main__.py` calls `cli()` so
  `python -m sebastian_telegram` and the console script are the same path.

## Write these failing tests first

Create `tests/test_skeleton.py` (or similar):

- `test_package_imports_and_exposes_a_version` — importing `sebastian_telegram`
  works and `__version__` is a non-empty string.
- `test_module_entrypoint_exists` — `sebastian_telegram.main.cli` is callable.

Run `pytest`; the tests should fail because the package does not exist yet.

## Build it

- Create `pyproject.toml` with package name `sebastian-telegram`, version
  `0.1.0`, `requires-python >= 3.12`, the dependency and optional dev extras,
  the console script, and pytest config.
- Create `src/sebastian_telegram/__init__.py` with `__version__`.
- Create `src/sebastian_telegram/__main__.py` and a minimal
  `src/sebastian_telegram/main.py` whose `cli()` prints a placeholder or does
  nothing yet.
- Add `.gitignore` for `.venv/`, `__pycache__/`, `*.egg-info/`, `.pytest_cache/`,
  `build/`, `dist/`.
- Create a virtualenv and install the package editable with dev extras:
  `pip install -e '.[dev]'`.

## Verify

- `pytest` goes green.
- `.venv/bin/sebastian-telegram` and `.venv/bin/python -m sebastian_telegram`
  both run.
- `.venv/bin/pip show sebastian-telegram` shows the editable install.

## If you get stuck

- "No module named sebastian_telegram" while running tests: check
  `pythonpath = ["src"]` in the pytest config, or the editable install.
- Console script missing: reinstall after adding `[project.scripts]`.

## Reference

`fe8708f` — `pyproject.toml`, `.gitignore`, `src/sebastian_telegram/__init__.py`,
`__main__.py`, `main.py`.
