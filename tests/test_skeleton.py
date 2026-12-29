from pathlib import Path


def test_package_imports_and_exposes_a_version():
    import sebastian_telegram

    assert sebastian_telegram.__version__


def test_module_entrypoint_exists():
    import sebastian_telegram.main

    sebastian_telegram.main.cli()


def test_console_script_points_at_cli():
    import tomllib

    toml_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    toml_content = tomllib.load(toml_path.open("rb"))

    script_entry = toml_content["project"]["scripts"]["sebastian-telegram"]

    assert script_entry == "sebastian_telegram.main:cli"
