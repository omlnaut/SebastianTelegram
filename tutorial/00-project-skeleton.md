# L0 — Project skeleton & dev loop

**Depth:** D (packaging, imports, entrypoints, pytest wiring)
**Reference:** `fe8708f` — `pyproject.toml`, `.gitignore`, package layout

## Why this step

Before any Telegram or `pi` work, get a package you can install, import, run,
and test with one command. Every later lesson ends with a failing test that you
turn green. Getting the project layout and test loop right now prevents
"works on my machine" import confusion later.

## Concepts in depth

### `pyproject.toml` and the build backend

`pyproject.toml` is both project metadata and build configuration:

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "sebastian-telegram"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = []

[project.optional-dependencies]
dev = ["pytest>=8"]

[project.scripts]
sebastian-telegram = "sebastian_telegram.main:cli"

[tool.setuptools.packages.find]
where = ["src"]
```

- **`build-system`** tells pip which backend builds/installs the project. The
  backend reads `[project]`, discovers the package under `src/`, and installs
  it into the active environment.
- **Dependencies at this stage are only what this stage needs.** No runtime
  dependency yet; `pytest` is the only dev tool. Lesson 1 adds `httpx` and
  `pytest-asyncio` when the code first needs them.
- **Version** lives in the package as well (`__version__`) so code can report
  it and tests can assert the import is real.

### `src/` layout vs flat layout

Source lives in `src/sebastian_telegram/`; tests in `tests/`.

Why not a flat `sebastian_telegram/` at the repo root? With `python -m pytest`
run from the repo root, Python puts the current directory on `sys.path`. A
flat package would then be imported from the working tree even if the
installation is broken, hiding packaging errors. With `src/`, the package is
only importable when it is installed (editable or otherwise) — provided you do
not configure pytest to add `src` to the path (no `pythonpath = ["src"]`; that
would defeat the whole point).

That gives two things:

1. Your tests exercise the installed package metadata and entrypoints.
2. Imports fail loudly if packaging is wrong, instead of accidentally working
   in the checkout only.

### Editable install mechanics

`pip install -e '.[dev]'` does an **editable** install:

- It installs the `dev` optional dependencies (`pytest`) into `.venv`.
- It writes metadata plus a small `.pth`/finder hook pointing at
  `src/sebastian_telegram/`, so edits take effect without reinstalling.
- It creates console scripts in `.venv/bin/`.

`pip show sebastian-telegram` should show the location as the repo checkout
(editable). Without `-e`, pip copies files into `site-packages`, and your edits
would not be picked up until reinstall — a common source of "my change did
nothing".

### Console scripts

```toml
[project.scripts]
sebastian-telegram = "sebastian_telegram.main:cli"
```

On install, pip generates `.venv/bin/sebastian-telegram`, a tiny Python
wrapper that imports `sebastian_telegram.main` and calls `cli()`. That matters
later: the systemd unit can execute this script directly, so the main process
in `systemctl status` is the bridge itself, not a shell wrapper.

### Module entry

`src/sebastian_telegram/__main__.py` calls `cli()`:

```python
from .main import cli

if __name__ == "__main__":
    cli()
```

Then `python -m sebastian_telegram` and `.venv/bin/sebastian-telegram` are the
same path.

### Pytest configuration

Put test discovery in `[tool.pytest.ini_options]`:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
```

- `testpaths` makes plain `pytest` discover `tests/`.
- Do **not** add `pythonpath = ["src"]`. It looks convenient, but it puts
  `src/` on `sys.path` and lets tests import from the checkout even when the
  package is not installed or packaging is broken — exactly the failure mode
  the `src/` layout exists to catch. The rule is simple: install the package
  editable (`pip install -e '.[dev]'`) before running tests.
- Async test settings (`asyncio_mode`, loop scope) arrive in Lesson 1 with the
  first async test.

### `.gitignore`

Ignore `.venv/`, `__pycache__/`, `*.egg-info/`, `.pytest_cache/`, `build/`,
`dist/`. Never commit virtual environments or generated metadata.

## Write these failing tests first

### Create the importable skeleton first

Create a minimal package that can be installed and imported, but deliberately
leave the three things these tests pin unfinished. Otherwise the tests stop at
import with `ModuleNotFoundError` instead of failing on the behaviour they are
supposed to check.

Files to create:

- `pyproject.toml`: a valid build setup with `[build-system]`, `[project]`
  (`name = "sebastian-telegram"`, `version = "0.1.0"`,
  `requires-python = ">=3.12"`), `dev = ["pytest>=8"]`, and
  `[tool.setuptools.packages.find] where = ["src"]`. Leave out
  `[project.scripts]` for now — the console-script test is supposed to fail
  until you add it in “Build it”.
- `src/sebastian_telegram/__init__.py`: `__version__ = ""` as a placeholder, so
  the version test collects and fails its assertion.
- `src/sebastian_telegram/main.py`: an empty module for now (no `cli` yet), so
  the entrypoint test collects and fails on the missing callable.

Then install the skeleton editable (needed so `sebastian_telegram` is
importable under the `src/` layout):

```bash
.venv/bin/pip install -e '.[dev]'
```

Do not add `__main__.py` yet; you add it under “Build it”. The skeleton is only
the installable shell the tests import and read.

### Tests

Each test below names the test type, the thing under test, its setup, and what
it asserts:

- **Package/import test** — `test_package_imports_and_exposes_a_version`.
  - **Call under test:** `import sebastian_telegram` and read
    `sebastian_telegram.__version__`.
  - **Setup:** the editable-installed skeleton package.
  - **Assert:** importing succeeds and `__version__` is a non-empty string.
- **Entrypoint import test** — `test_module_entrypoint_exists`.
  - **Call under test:** `import sebastian_telegram.main` and access
    `sebastian_telegram.main.cli`.
  - **Setup:** the same editable-installed skeleton.
  - **Assert:** `cli` exists and is callable (calling it with no arguments
    returns without raising).
- **Static packaging test (no package import needed)** —
  `test_console_script_points_at_cli`.
  - **Call under test:** read the repo's `pyproject.toml` with `tomllib.load`.
  - **Setup:** the repo checkout; no installed code required.
  - **Assert:** `[project.scripts]["sebastian-telegram"] ==
    "sebastian_telegram.main:cli"`. This pins the contract the systemd unit
    relies on.

Create `tests/test_skeleton.py` (and `tests/__init__.py` if you want a test
package) with these tests. Run `pytest`; the tests should collect and fail
inside their bodies (empty `__version__`, missing `cli`, missing script entry),
not during import.

## Build it

- Create `pyproject.toml` with:
  - `name = "sebastian-telegram"`, `version = "0.1.0"`,
    `requires-python = ">=3.12"` (or your installed 3.12+),
  - `dependencies = []` (nothing needed yet),
  - `dev = ["pytest>=8"]`,
  - the console script,
  - `[tool.setuptools.packages.find] where = ["src"]`,
  - pytest `testpaths` (and no `pythonpath`).
- Create `src/sebastian_telegram/__init__.py` with `__version__ = "0.1.0"`.
- Create `src/sebastian_telegram/__main__.py` calling `cli()`.
- Create a minimal `src/sebastian_telegram/main.py` whose `cli()` prints a
  placeholder or does nothing yet.
- Add `.gitignore`.
- Create a virtualenv and install the package editable with dev extras:

  ```bash
  python3 -m venv .venv
  .venv/bin/pip install -e '.[dev]'
  ```

## Verify

- `.venv/bin/pytest` (or `.venv/bin/python -m pytest`) goes green.
- `.venv/bin/sebastian-telegram` and `.venv/bin/python -m sebastian_telegram`
  both run.
- `.venv/bin/pip show sebastian-telegram` shows the editable install, and
  `.venv/bin/python -c "import sebastian_telegram; print(sebastian_telegram.__file__)"`
  points into `src/sebastian_telegram/`.
- Inspect `.venv/bin/sebastian-telegram`: it should be a small generated
  wrapper, not your source file.

## If you get stuck

- "No module named sebastian_telegram" while running tests: install the
  package editable (`pip install -e '.[dev]'`) and invoke tests with
  `.venv/bin/pytest` from the repo root.
- Console script missing: reinstall after adding `[project.scripts]`.
- Edits not taking effect: you probably installed non-editable; reinstall with
  `-e`.
- Wrong Python version: make sure `.venv/bin/python --version` is 3.12+ and
  that you invoke `.venv/bin/pytest`, not a global pytest from another Python.

## Reference

`fe8708f` — `pyproject.toml`, `.gitignore`, `src/sebastian_telegram/__init__.py`,
`__main__.py`, `main.py`.
