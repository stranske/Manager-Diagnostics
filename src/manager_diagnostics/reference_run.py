"""Deterministic reference-run entry point for manager_diagnostics."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from manager_diagnostics.boundary import (
    build_artifact_entry,
    build_manifest,
    build_run_record,
    derive_run_id,
    sha256_file,
)


def greet(name: str) -> str:
    """Return the placeholder payload of the template reference run.

    The interop reference run still emits the template's greeting file. It moves to a real
    tool's output once the first tool has merged.
    """
    return f"Hello, {name}!"


def _default_input_path() -> Path:
    """Resolve interop/reference_input.json from cwd or repository root."""
    cwd_candidate = Path.cwd() / "interop" / "reference_input.json"
    if cwd_candidate.is_file():
        return cwd_candidate
    return Path(__file__).resolve().parents[2] / "interop" / "reference_input.json"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _load_names(input_path: Path) -> list[str]:
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("reference input must be a JSON object")
    names = payload.get("names")
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("reference input 'names' must be a list of strings")
    return names


def run_reference(output_dir: Path, *, input_path: Path | None = None) -> Path:
    """Execute the deterministic reference run and return the output directory."""
    resolved_input = input_path if input_path is not None else _default_input_path()
    names = _load_names(resolved_input)
    input_sha256 = sha256_file(resolved_input)
    run_id = derive_run_id(input_sha256)
    git_sha = os.environ.get("GITHUB_SHA") or None

    output_dir.mkdir(parents=True, exist_ok=True)

    greetings: dict[str, str] = {name: greet(name) for name in names}
    greetings_path = output_dir / "greetings.json"
    _write_json(greetings_path, greetings)

    run_record = build_run_record(
        run_id=run_id,
        input_refs=[f"sha256:{input_sha256}"],
        artifact_ids=["greetings.json", "run.json"],
        git_sha=git_sha,
    )
    run_path = output_dir / "run.json"
    _write_json(run_path, run_record)

    artifacts = [
        build_artifact_entry(
            path=greetings_path,
            relative_path="greetings.json",
            kind="data",
        ),
        build_artifact_entry(
            path=run_path,
            relative_path="run.json",
            kind="envelope",
        ),
    ]
    manifest = build_manifest(run_id=run_id, artifacts=artifacts, git_sha=git_sha)
    manifest_path = output_dir / "manifest.json"
    _write_json(manifest_path, manifest)

    return output_dir


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: python -m manager_diagnostics.reference_run <output_dir>."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path, help="Output directory for run artifacts.")
    args = parser.parse_args(argv)
    run_reference(args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
