"""Tests for tool discovery and the command line."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from manager_diagnostics import __version__, cli


def _write_tool(folder: Path, name: str, body: str) -> None:
    (folder / f"{name}.py").write_text(body, encoding="utf-8")


@pytest.fixture
def tool_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """An empty stand-in for ``manager_diagnostics.tools`` that a test can add modules to."""
    folder = tmp_path / "fake_tools"
    folder.mkdir()
    (folder / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for loaded in [name for name in sys.modules if name.startswith("fake_tools")]:
        monkeypatch.delitem(sys.modules, loaded)
    import fake_tools  # type: ignore[import-not-found]

    package: types.ModuleType = fake_tools
    return package


GOOD_TOOL = """
SUMMARY = "adds one to a number"

def add_arguments(parser):
    parser.add_argument("--number", type=int, default=1)

def run(args):
    print(args.number + 1)
    return 0
"""


def test_version_is_a_string() -> None:
    assert __version__ == "0.1.0"


def test_tool_command_uses_hyphens() -> None:
    assert cli.tool_command("fee_replay") == "fee-replay"


def test_discovery_finds_a_tool_and_skips_helpers(tool_package: types.ModuleType) -> None:
    folder = Path(tool_package.__path__[0])
    _write_tool(folder, "add_one", GOOD_TOOL)
    _write_tool(folder, "_helper", "VALUE = 1\n")
    found = cli.discover_tools(tool_package)
    assert list(found) == ["add-one"]
    assert found["add-one"].SUMMARY == "adds one to a number"


def test_discovery_rejects_a_tool_missing_a_required_name(tool_package: types.ModuleType) -> None:
    _write_tool(Path(tool_package.__path__[0]), "broken", 'SUMMARY = "no run function"\n')
    with pytest.raises(RuntimeError, match="missing: add_arguments, run"):
        cli.discover_tools(tool_package)


def test_list_states_a_count_of_zero() -> None:
    assert cli.format_tool_list({}) == "0 tools installed"


def test_list_names_each_tool(tool_package: types.ModuleType) -> None:
    _write_tool(Path(tool_package.__path__[0]), "add_one", GOOD_TOOL)
    text = cli.format_tool_list(cli.discover_tools(tool_package))
    assert text.splitlines() == ["1 tools installed", "  add-one: adds one to a number"]


def test_parser_runs_a_discovered_tool(
    tool_package: types.ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_tool(Path(tool_package.__path__[0]), "add_one", GOOD_TOOL)
    found = cli.discover_tools(tool_package)
    args = cli.build_parser(found).parse_args(["add-one", "--number", "41"])
    assert found[args.tool].run(args) == 0
    assert capsys.readouterr().out.strip() == "42"


def test_main_list_exits_zero_and_prints_the_count(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--list"]) == 0
    assert "tools installed" in capsys.readouterr().out.splitlines()[0]


def test_main_without_a_tool_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    assert "tools installed" in capsys.readouterr().out


def test_main_runs_an_installed_tool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = types.ModuleType("stand_in")
    module.SUMMARY = "stand-in tool"  # type: ignore[attr-defined]
    module.add_arguments = lambda parser: parser.add_argument("--code", type=int)  # type: ignore[attr-defined]
    module.run = lambda args: args.code  # type: ignore[attr-defined]
    monkeypatch.setattr(cli, "discover_tools", lambda: {"stand-in": module})
    assert cli.main(["stand-in", "--code", "7"]) == 7
    assert capsys.readouterr().out == ""
