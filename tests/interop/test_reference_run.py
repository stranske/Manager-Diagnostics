"""Tests for the manager_diagnostics Level 1 interoperability reference run."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from manager_diagnostics.boundary import REPO, sha256_file
from manager_diagnostics.reference_run import main as reference_run_main
from manager_diagnostics.reference_run import run_reference

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import validate_run_contract  # noqa: E402

SYNCED_INTEROP_FILES = (
    "scripts/interop_self_check.py",
    "scripts/validate_run_contract.py",
    "docs/contracts/schemas/fact-set-v1.schema.json",
    "docs/contracts/dictionary/terms.json",
    ".github/workflows/interop-self-check.yml",
)


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    src_path = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing}" if existing else src_path
    return env


def _relative_files(run_dir: Path) -> dict[str, Path]:
    return {
        path.relative_to(run_dir).as_posix(): path
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    }


def test_synced_interop_files_are_present() -> None:
    missing = [rel for rel in SYNCED_INTEROP_FILES if not (REPO_ROOT / rel).is_file()]
    assert not missing, f"Missing synced interoperability files: {missing}"


def test_reference_run_twice_gives_equal_data_product_hashes(tmp_path: Path) -> None:
    run1 = tmp_path / "run-1"
    run2 = tmp_path / "run-2"

    assert reference_run_main([str(run1)]) == 0
    time.sleep(0.01)
    assert reference_run_main([str(run2)]) == 0

    skip = {"run.json", "manifest.json"}
    files1 = {rel: path for rel, path in _relative_files(run1).items() if rel not in skip}
    files2 = {rel: path for rel, path in _relative_files(run2).items() if rel not in skip}

    assert set(files1) == {"greetings.json"}
    assert set(files1) == set(files2)
    for rel in sorted(files1):
        assert sha256_file(files1[rel]) == sha256_file(files2[rel]), f"hash mismatch for {rel}"

    greetings_raw = (run1 / "greetings.json").read_text(encoding="utf-8")
    greetings = json.loads(greetings_raw)
    assert greetings == {"Alice": "Hello, Alice!", "World": "Hello, World!"}
    assert list(greetings.keys()) == ["Alice", "World"]


def test_reference_run_envelope_and_manifest_pass_the_shared_validator(tmp_path: Path) -> None:
    run_dir = tmp_path / "reference"
    assert reference_run_main([str(run_dir)]) == 0

    run_json_path = run_dir / "run.json"
    manifest_path = run_dir / "manifest.json"
    envelope: dict[str, Any] = json.loads(run_json_path.read_text(encoding="utf-8"))
    manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert "recorded_at" not in envelope
    input_sha256 = sha256_file(REPO_ROOT / "interop" / "reference_input.json")
    assert envelope["run_id"] == f"run_{input_sha256[:32]}"

    registry: dict[str, Any] = {
        "schema_version": "backplane-participants/v1",
        "contract": "run-contract/v1",
        "participants": [
            {
                "repo": REPO,
                "role": "producer",
                "status": "emitting",
                "required_sections": [],
                "emitted_evidence_policy": validate_run_contract.EMITTED_EVIDENCE_POLICY,
                "contract_version": "run-contract/v1",
            }
        ],
    }

    report = validate_run_contract.validate_envelope(
        envelope=envelope,
        schema_dir=REPO_ROOT / "docs" / "contracts" / "schemas",
        registry=registry,
        repo=REPO,
        manifest=manifest,
        run_json=run_json_path,
    )

    assert not report.skipped
    assert report.conformant, f"Unexpected violations: {report.violations}"
    assert report.violations == []


def test_self_check_grades_template_at_level_1() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "interop_self_check.py"),
            "--producer",
            str(REPO_ROOT / "interop" / "producer.json"),
            "--json",
        ],
        cwd=REPO_ROOT,
        env=_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}\nstdout: {result.stdout}"

    payload = json.loads(result.stdout)
    assert payload["repo"] == REPO
    assert payload["level"] == "1"
    assert "tracked_variables" in payload["next"]

    levels_by_number = {entry["level"]: entry for entry in payload["levels"]}
    assert levels_by_number[0]["status"] == "pass"
    assert levels_by_number[1]["status"] == "pass"
    assert levels_by_number[2]["status"] == "fail"


def test_emit_reference_run_script_is_executable_and_writes_run_json(tmp_path: Path) -> None:
    script_path = REPO_ROOT / "scripts" / "emit_reference_run.sh"
    assert script_path.is_file()
    mode = script_path.stat().st_mode
    assert mode & stat.S_IXUSR
    assert os.access(script_path, os.X_OK)

    out_dir = tmp_path / "emitted"
    result = subprocess.run(
        [str(script_path), str(out_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}\nstdout: {result.stdout}"

    assert (out_dir / "run.json").is_file()
    assert (out_dir / "manifest.json").is_file()
    assert (out_dir / "greetings.json").is_file()

    envelope = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
    assert envelope["schema_version"] == "run-contract/v1"
    assert envelope["repo"] == REPO


@pytest.mark.parametrize(
    ("raw_payload", "expected_message"),
    [
        (["World", "Alice"], "must be a JSON object"),
        ({}, "must be a list of strings"),
        ({"names": "World"}, "must be a list of strings"),
        ({"names": ["World", 123]}, "must be a list of strings"),
    ],
    ids=["non-object", "missing-names", "non-list-names", "non-string-member"],
)
def test_reference_run_rejects_invalid_input(
    tmp_path: Path,
    raw_payload: object,
    expected_message: str,
) -> None:
    bad_input = tmp_path / "bad_input.json"
    bad_input.write_text(json.dumps(raw_payload), encoding="utf-8")
    out_dir = tmp_path / "out"

    with pytest.raises(ValueError, match=expected_message):
        run_reference(out_dir, input_path=bad_input)

    assert not out_dir.exists()
