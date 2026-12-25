"""Tests for atomic paired output publishing and tool write behaviour."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from manager_diagnostics import cli
from manager_diagnostics.outputs import publish_pair

ALPHA_DATA = Path(__file__).resolve().parent / "data" / "alpha_check"
MARKING_DATA = Path(__file__).resolve().parent / "data" / "marking_checks"
PEER_DATA = (
    Path(__file__).resolve().parent / "data" / "peer_rank" / "worked_example_with_incomplete"
)
FEE_DATA = Path(__file__).resolve().parent / "data" / "fee_replay"
RULE_DATA = Path(__file__).resolve().parent / "data" / "rule_calibrator" / "independent"


def _no_staging_files(out_dir: Path, stem: str) -> None:
    staging = [p for p in out_dir.iterdir() if p.name.startswith(f".{stem}.")]
    assert staging == []


@pytest.mark.parametrize(
    "blocked_name",
    ["pair.json", "pair.xlsx"],
)
def test_publish_pair_refuses_a_final_name_that_is_a_directory(
    tmp_path: Path, blocked_name: str
) -> None:
    out_dir = tmp_path / "out"
    (out_dir / blocked_name).mkdir(parents=True)

    def write_workbook(path: Path) -> None:
        path.write_bytes(b"wb")

    with pytest.raises(OSError, match=f"{blocked_name} is a folder"):
        publish_pair(out_dir, "pair", write_workbook, {"v": 1})

    assert not (out_dir / "pair.xlsx").is_file()
    assert not (out_dir / "pair.json").is_file()
    assert (out_dir / blocked_name).is_dir()
    _no_staging_files(out_dir, "pair")


def test_publish_pair_keeps_the_previous_pair_when_the_second_move_fails(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    first_xlsx = b"first-workbook"
    first_json = b'{\n  "v": 1\n}\n'

    def write_first(path: Path) -> None:
        path.write_bytes(first_xlsx)

    publish_pair(out_dir, "pair", write_first, {"v": 1})
    saved_xlsx = (out_dir / "pair.xlsx").read_bytes()
    saved_json = (out_dir / "pair.json").read_bytes()
    assert saved_xlsx == first_xlsx
    assert saved_json == first_json

    def write_second(path: Path) -> None:
        path.write_bytes(b"second-workbook")

    original_replace = Path.replace
    move_count = 0

    def failing_replace(self: Path, target: Path) -> Path:
        nonlocal move_count
        move_count += 1
        if move_count == 2 and self.name.endswith(".staging"):
            raise OSError("simulated second move failure")
        return original_replace(self, target)

    with (
        patch.object(Path, "replace", failing_replace),
        pytest.raises(OSError, match="simulated second move failure"),
    ):
        publish_pair(out_dir, "pair", write_second, {"v": 2})

    assert (out_dir / "pair.xlsx").read_bytes() == saved_xlsx
    assert (out_dir / "pair.json").read_bytes() == saved_json
    _no_staging_files(out_dir, "pair")


def test_publish_pair_leaves_no_workbook_when_second_move_fails_on_first_publish(
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    def write_wb(path: Path) -> None:
        path.write_bytes(b"new-workbook")

    original_replace = Path.replace
    move_count = 0

    def failing_replace(self: Path, target: Path) -> Path:
        nonlocal move_count
        move_count += 1
        if move_count == 2 and self.name.endswith(".staging"):
            raise OSError("simulated second move failure")
        return original_replace(self, target)

    with (
        patch.object(Path, "replace", failing_replace),
        pytest.raises(OSError, match="simulated second move failure"),
    ):
        publish_pair(out_dir, "pair", write_wb, {"v": 1})

    assert not (out_dir / "pair.xlsx").exists()
    assert not (out_dir / "pair.json").exists()
    _no_staging_files(out_dir, "pair")


TOOL_WORKED_CASES: list[tuple[str, list[str], str, Path]] = [
    (
        "alpha-check",
        ["alpha-check", "--fund-dir", str(ALPHA_DATA), "--out", "{out}"],
        "alpha-check",
        ALPHA_DATA,
    ),
    (
        "marking-checks",
        [
            "marking-checks",
            "--fund-dir",
            str(MARKING_DATA),
            "--out",
            "{out}",
            "--window",
            "36",
        ],
        "marking-checks",
        MARKING_DATA,
    ),
    (
        "peer-rank",
        [
            "peer-rank",
            "--fund-dir",
            str(PEER_DATA),
            "--out",
            "{out}",
            "--window",
            "6",
            "--block",
            "3",
            "--resamples",
            "2000",
            "--seed",
            "0",
        ],
        "peer-rank",
        PEER_DATA,
    ),
    (
        "fee-replay",
        ["fee-replay", "--fund-dir", str(FEE_DATA), "--out", "{out}"],
        "fee-replay",
        FEE_DATA,
    ),
    (
        "rule-calibrator",
        ["rule-calibrator", "--fund-dir", str(RULE_DATA), "--out", "{out}"],
        "rule-calibrator",
        RULE_DATA,
    ),
]


@pytest.mark.parametrize("name,argv_template,stem,fund_dir", TOOL_WORKED_CASES)
def test_every_tool_reports_an_output_folder_that_is_a_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    argv_template: list[str],
    stem: str,
    fund_dir: Path,
) -> None:
    blocked = tmp_path / f"blocked_{name}"
    blocked.write_text("already here", encoding="utf-8")
    argv = [part.format(out=blocked) for part in argv_template]
    code = cli.main(argv)
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed: cannot write the output files")
    assert blocked.read_text(encoding="utf-8") == "already here"


@pytest.mark.parametrize("name,argv_template,stem,fund_dir", TOOL_WORKED_CASES)
def test_every_tool_leaves_no_half_written_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    argv_template: list[str],
    stem: str,
    fund_dir: Path,
) -> None:
    out_dir = tmp_path / f"out_{name}"
    (out_dir / f"{stem}.json").mkdir(parents=True)
    argv = [part.format(out=out_dir) for part in argv_template]
    code = cli.main(argv)
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed: cannot write the output files")
    names = sorted(path.name for path in out_dir.iterdir())
    assert f"{stem}.xlsx" not in names
    _no_staging_files(out_dir, stem)
