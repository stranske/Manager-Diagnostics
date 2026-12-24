"""Command line for Manager-Diagnostics.

Every module in ``manager_diagnostics.tools`` is one diagnostic. The command line finds them at
run time, so adding a diagnostic means adding one module and changing no shared file.

A tool module must define three names:

``SUMMARY``
    One line saying what the tool reports.
``add_arguments(parser)``
    Adds the tool's own options to an ``argparse`` parser.
``run(args)``
    Does the work and returns the process exit code.
"""

from __future__ import annotations

import argparse
import importlib
import pkgutil
import sys
from collections.abc import Sequence
from types import ModuleType

from manager_diagnostics import __version__, tools

REQUIRED_NAMES = ("SUMMARY", "add_arguments", "run")


def tool_command(module_name: str) -> str:
    """Return the command a tool module is run by: ``fee_replay`` becomes ``fee-replay``."""
    return module_name.replace("_", "-")


def discover_tools(package: ModuleType = tools) -> dict[str, ModuleType]:
    """Import every tool module in ``package`` and return them keyed by command name.

    Modules whose names start with an underscore are helpers and are skipped. A module that
    lacks one of the required names is a defect, so it raises instead of being left out.
    """
    found: dict[str, ModuleType] = {}
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda item: item.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        missing = [name for name in REQUIRED_NAMES if not hasattr(module, name)]
        if missing:
            raise RuntimeError(f"tool module {module.__name__} is missing: {', '.join(missing)}")
        found[tool_command(info.name)] = module
    return found


def format_tool_list(found: dict[str, ModuleType]) -> str:
    """Return the text ``--list`` prints. It states the count, including a count of zero."""
    lines = [f"{len(found)} tools installed"]
    lines.extend(f"  {name}: {module.SUMMARY}" for name, module in found.items())
    return "\n".join(lines)


def build_parser(found: dict[str, ModuleType]) -> argparse.ArgumentParser:
    """Build the parser with one sub-command per discovered tool."""
    parser = argparse.ArgumentParser(
        prog="manager-diagnostics",
        description="Small, auditable diagnostics for hedge fund manager selection.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--list", action="store_true", help="list the installed tools and exit")
    subparsers = parser.add_subparsers(dest="tool", metavar="TOOL")
    for name, module in found.items():
        sub = subparsers.add_parser(name, help=module.SUMMARY, description=module.SUMMARY)
        module.add_arguments(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    found = discover_tools()
    parser = build_parser(found)
    args = parser.parse_args(argv)
    if args.list or args.tool is None:
        print(format_tool_list(found))
        return 0 if args.list else 2
    exit_code: int = found[args.tool].run(args)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
