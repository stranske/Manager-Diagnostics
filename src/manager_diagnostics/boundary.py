"""Interoperability boundary helpers for run-contract/v1 and artifact-manifest/v1."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from manager_diagnostics import __version__

REPO = "stranske/Manager-Diagnostics"
TOOL = "manager-diagnostics-reference-run"
GITHUB_ISSUE = "stranske/Workflows#2743"
RUN_SCHEMA_VERSION = "run-contract/v1"
MANIFEST_SCHEMA_VERSION = "artifact-manifest/v1"


def sha256_file(path: Path) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of a file's bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def derive_run_id(input_sha256: str) -> str:
    """Derive a deterministic run_id from the input SHA-256 hex digest."""
    return f"run_{input_sha256[:32]}"


def build_artifact_entry(
    *,
    path: Path,
    relative_path: str,
    kind: str,
    media_type: str = "application/json",
) -> dict[str, Any]:
    """Build one artifact-manifest/v1 entry for a file inside the run directory."""
    return {
        "artifact_id": relative_path,
        "name": relative_path,
        "kind": kind,
        "path": relative_path,
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "media_type": media_type,
    }


def build_run_record(
    *,
    run_id: str,
    input_refs: Sequence[str],
    artifact_ids: Sequence[str],
    git_sha: str | None = None,
    status: str = "success",
) -> dict[str, Any]:
    """Build a run-contract/v1 run envelope dictionary without wall-clock fields."""
    return {
        "schema_version": RUN_SCHEMA_VERSION,
        "repo": REPO,
        "tool": TOOL,
        "run_id": run_id,
        "status": status,
        "actor": {
            "kind": "ci",
            "id": TOOL,
        },
        "inputs": {
            "validated": True,
            "refs": list(input_refs),
        },
        "outputs": {
            "manifest_ref": "manifest.json",
            "artifact_ids": list(artifact_ids),
        },
        "provenance": {
            "tool_version": __version__,
            "git_sha": git_sha or None,
        },
        "github_issue": GITHUB_ISSUE,
    }


def build_manifest(
    *,
    run_id: str,
    artifacts: Sequence[dict[str, Any]],
    git_sha: str | None = None,
) -> dict[str, Any]:
    """Build an artifact-manifest/v1 dictionary for the emitted run artifacts."""
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "run_id": run_id,
        "tool": TOOL,
        "git_sha": git_sha or None,
        "artifacts": list(artifacts),
    }
