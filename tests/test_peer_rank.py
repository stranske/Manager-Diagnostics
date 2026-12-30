"""Tests for the peer rank diagnostic tool."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import formulas
import numpy as np
import openpyxl
import pytest

from manager_diagnostics import cli
from manager_diagnostics.inputs import MonthlyTable, read_monthly_csv
from manager_diagnostics.tools.peer_rank import (
    NotComputedError,
    RankResult,
    ResamplingResult,
    compute_peer_rank,
    quartile_for_percentile,
    resample_peer_rank,
    write_workbook,
)
from tests.workbook_rules import array_formulas

DATA_DIR = Path(__file__).resolve().parent / "data" / "peer_rank"
WORKED_DIR = DATA_DIR / "worked_example"
WORKED_INCOMPLETE_DIR = DATA_DIR / "worked_example_with_incomplete"


def _month_labels(count: int, start_year: int = 2022) -> tuple[str, ...]:
    return tuple(f"{start_year + m // 12:04d}-{m % 12 + 1:02d}" for m in range(count))


def _synthetic_tables(
    *,
    seed: int,
    months: int = 36,
    peer_count: int = 12,
    common_std: float,
    noise_std: float,
    peer_mean: float = 0.005,
    fund_mean: float = 0.005,
) -> tuple[MonthlyTable, MonthlyTable]:
    rng = np.random.default_rng(seed)
    labels = _month_labels(months)
    common = rng.normal(0.0, common_std, size=months)
    fund_vals = fund_mean + common + rng.normal(0.0, noise_std, size=months)
    peer_cols: dict[str, tuple[float | None, ...]] = {}
    for idx in range(1, peer_count + 1):
        vals = peer_mean + common + rng.normal(0.0, noise_std, size=months)
        peer_cols[f"peer_{idx}"] = tuple(float(v) for v in vals)
    returns = MonthlyTable(labels, {"net_return": tuple(float(v) for v in fund_vals)})
    peers = MonthlyTable(labels, peer_cols)
    return returns, peers


def _extract_scalar(value: Any) -> Any:
    """Unwrap a 1x1 array/Array value returned by ``formulas``."""
    raw = value.value if hasattr(value, "value") else value
    while isinstance(raw, np.ndarray):
        raw = raw.item() if raw.size == 1 else raw.flat[0]
    return raw


def test_peer_rank_worked_example() -> None:
    returns = read_monthly_csv(WORKED_DIR / "returns.csv")
    peers = read_monthly_csv(WORKED_DIR / "peers.csv")

    result = compute_peer_rank(returns, peers, window=6)
    assert len(result.complete_peer_returns) == 8
    assert result.fund_annual_return == pytest.approx(0.126818, abs=1e-6)
    assert result.peer_annual_return["peer_5"] == pytest.approx(0.126825, abs=1e-6)
    assert result.rank == 5
    assert result.rank_of == 9
    assert result.percentile == pytest.approx(50.0)

    flat_fund = MonthlyTable(returns.months, {"net_return": (0.010,) * 6})
    tied = compute_peer_rank(flat_fund, peers, window=6)
    assert tied.rank == 4
    assert tied.rank_of == 9
    assert tied.percentile == pytest.approx(56.25)


def test_peer_rank_bounds_for_incomplete_peers() -> None:
    returns = read_monthly_csv(WORKED_INCOMPLETE_DIR / "returns.csv")
    peers = read_monthly_csv(WORKED_INCOMPLETE_DIR / "peers.csv")

    result = compute_peer_rank(returns, peers, window=6)
    assert len(result.complete_peer_returns) == 8
    assert len(result.incomplete_peer_returns) == 2
    assert result.worst_percentile == pytest.approx(40.0)
    assert result.best_percentile == pytest.approx(60.0)
    assert result.worst_rank == 7
    assert result.best_rank == 5
    assert result.stopped_or_late_peers == ("peer_stopped",)
    assert "peer_late_start" in result.incomplete_peer_returns
    assert "peer_late_start" not in result.stopped_or_late_peers


def test_peer_rank_range_collapses_without_variation() -> None:
    peers = read_monthly_csv(WORKED_DIR / "peers.csv")
    constant_fund = MonthlyTable(peers.months, {"net_return": (0.009,) * 6})

    result = compute_peer_rank(constant_fund, peers, window=6)
    resampling = resample_peer_rank(result, block=3, resamples=2000, seed=0)
    assert resampling.percentile_p5 == pytest.approx(50.0)
    assert resampling.percentile_p95 == pytest.approx(50.0)
    assert resampling.quartile == "second"
    assert resampling.quartile_reason is None


def test_peer_rank_resamples_months_jointly() -> None:
    widths: list[float] = []
    for seed in range(20):
        returns, peers = _synthetic_tables(
            seed=seed,
            months=36,
            peer_count=12,
            common_std=0.04,
            noise_std=0.01,
            peer_mean=0.005,
            fund_mean=0.012,
        )
        rank = compute_peer_rank(returns, peers, window=36)
        resampling = resample_peer_rank(rank, block=3, resamples=1000, seed=seed)
        widths.append(resampling.range_width)

    assert float(np.median(widths)) < 20.0


def test_peer_rank_range_reflects_skill() -> None:
    equal_widths: list[float] = []
    equal_not_determined = 0
    strong_p5_at_least_75 = 0
    strong_top_quartile = 0

    for seed in range(50):
        eq_returns, eq_peers = _synthetic_tables(
            seed=seed,
            months=36,
            peer_count=12,
            common_std=0.03,
            noise_std=0.02,
            peer_mean=0.005,
            fund_mean=0.005,
        )
        eq_rank = compute_peer_rank(eq_returns, eq_peers, window=36)
        eq_resamp = resample_peer_rank(eq_rank, block=3, resamples=1000, seed=seed)
        equal_widths.append(eq_resamp.range_width)
        if eq_resamp.quartile == "not determined":
            equal_not_determined += 1

        st_returns, st_peers = _synthetic_tables(
            seed=seed,
            months=36,
            peer_count=12,
            common_std=0.03,
            noise_std=0.02,
            peer_mean=0.005,
            fund_mean=0.025,
        )
        st_rank = compute_peer_rank(st_returns, st_peers, window=36)
        st_resamp = resample_peer_rank(st_rank, block=3, resamples=1000, seed=seed)
        if st_resamp.percentile_p5 >= 75.0:
            strong_p5_at_least_75 += 1
        if st_resamp.quartile == "top":
            strong_top_quartile += 1

    assert float(np.median(equal_widths)) >= 40.0
    assert equal_not_determined >= 35
    assert strong_p5_at_least_75 >= 45
    assert strong_top_quartile >= 45


def test_peer_rank_is_reproducible() -> None:
    returns, peers = _synthetic_tables(
        seed=8,
        months=36,
        peer_count=12,
        common_std=0.03,
        noise_std=0.02,
        peer_mean=0.005,
        fund_mean=0.005,
    )
    rank = compute_peer_rank(returns, peers, window=36)
    first = resample_peer_rank(rank, block=3, resamples=2000, seed=0)
    repeat = resample_peer_rank(rank, block=3, resamples=2000, seed=0)
    other = resample_peer_rank(rank, block=3, resamples=2000, seed=1)

    assert first == repeat
    assert (first.percentile_p5 != other.percentile_p5) or (
        first.percentile_p95 != other.percentile_p95
    )


def test_peer_rank_workbook_stores_formula_like_peer_names_as_text(tmp_path: Path) -> None:
    formula_like = "=1+1"
    months = ("2024-01", "2024-02", "2024-03")
    series: tuple[float, ...] = (0.01, 0.01, 0.01)
    complete: dict[str, tuple[float, ...]] = {f"peer_{idx}": series for idx in range(1, 8)}
    complete[formula_like] = series
    incomplete_name = "=incomplete"
    result = RankResult(
        months=months,
        fund_returns=series,
        complete_peer_returns=complete,
        incomplete_peer_returns={incomplete_name: (0.01, None, None)},
        ignored_peers=(),
        stopped_or_late_peers=("=stopped",),
        fund_growth=1.0,
        fund_annual_return=0.0,
        peer_growth={formula_like: 1.0},
        peer_annual_return={formula_like: 0.0},
        rank=5,
        rank_of=5,
        peers_higher=4,
        peers_lower=4,
        peers_equal=0,
        peers_beaten=4.0,
        percentile=50.0,
        worst_percentile=40.0,
        best_percentile=60.0,
        worst_rank=6,
        best_rank=4,
    )
    resampling = ResamplingResult(
        window_months=3,
        block_length=1,
        resamples=10,
        seed=0,
        percentile_p5=10.0,
        percentile_p95=90.0,
        range_width=80.0,
        quartile_shares={"top": 0.0, "second": 1.0, "third": 0.0, "bottom": 0.0},
        quartile="second",
        quartile_reason=None,
    )
    xlsx_path = tmp_path / "peer-rank.xlsx"
    write_workbook(xlsx_path, result, resampling)

    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    ws_data = wb["data"]
    ws_rank = wb["rank"]
    ws_resamp = wb["resampling"]

    data_col = next(
        col
        for col in range(2, ws_data.max_column + 1)
        if ws_data.cell(1, col).value == formula_like
    )
    assert ws_data.cell(1, data_col).data_type == "s"

    rank_row = next(
        row for row in range(2, ws_rank.max_row + 1) if ws_rank.cell(row, 1).value == formula_like
    )
    assert ws_rank.cell(rank_row, 1).data_type == "s"

    resamp_by_label = {
        str(ws_resamp.cell(row, 1).value): ws_resamp.cell(row, 2)
        for row in range(3, ws_resamp.max_row + 1)
    }
    assert resamp_by_label["incomplete_peers"].data_type == "s"
    assert resamp_by_label["stopped_or_late_peers"].data_type == "s"
    assert resamp_by_label["incomplete_peers"].value == incomplete_name
    assert resamp_by_label["stopped_or_late_peers"].value == "=stopped"


def test_peer_rank_workbook_agrees_with_python(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    exit_code = cli.main(
        [
            "peer-rank",
            "--fund-dir",
            str(WORKED_INCOMPLETE_DIR),
            "--out",
            str(out_dir),
            "--window",
            "6",
            "--block",
            "3",
            "--resamples",
            "2000",
            "--seed",
            "0",
        ]
    )
    assert exit_code == 0

    xlsx_path = out_dir / "peer-rank.xlsx"
    json_path = out_dir / "peer-rank.json"
    assert xlsx_path.exists()
    assert json_path.exists()

    payload = json.loads(json_path.read_text(encoding="utf-8"))

    # Inspect the saved workbook formulas directly (no macros, live formula strings).
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    assert wb.sheetnames == ["data", "rank", "resampling"]
    assert wb.vba_archive is None

    ws_rank = wb["rank"]
    entity_rows: dict[str, int] = {}
    summary_rows: dict[str, int] = {}
    in_summary = False
    for row_idx in range(2, ws_rank.max_row + 1):
        label = ws_rank.cell(row_idx, 1).value
        if label == "metric":
            in_summary = True
            continue
        if label is None:
            continue
        if in_summary:
            summary_rows[str(label)] = row_idx
        else:
            entity_rows[str(label)] = row_idx

    # Assert formula strings in the saved workbook for annualised returns, rank, percentile, bounds.
    expected_complete = ["fund", *payload["peers"]["complete"].keys()]
    for name in expected_complete:
        row_idx = entity_rows[name]
        growth_cell = ws_rank.cell(row_idx, 4).value
        ann_cell = ws_rank.cell(row_idx, 5).value
        assert isinstance(growth_cell, str) and growth_cell.startswith("=")
        assert isinstance(ann_cell, str) and ann_cell.startswith("=")

    summary_formula_keys = (
        "complete_peers",
        "incomplete_peers",
        "rank",
        "rank_of",
        "peers_beaten",
        "percentile",
        "worst_percentile",
        "best_percentile",
        "worst_rank",
        "best_rank",
    )
    for key in summary_formula_keys:
        cell_value = ws_rank.cell(summary_rows[key], 2).value
        assert isinstance(cell_value, str) and cell_value.startswith("=")

    ws_resamp = wb["resampling"]
    assert ws_resamp["A1"].value == "Python calculation: not a formula"
    resamp_map = {
        str(ws_resamp.cell(r, 1).value): ws_resamp.cell(r, 2).value
        for r in range(3, ws_resamp.max_row + 1)
    }
    assert resamp_map["W"] == 6
    assert resamp_map["L"] == 3
    assert resamp_map["B"] == 2000
    assert resamp_map["seed"] == 0
    assert resamp_map["quartile"] == payload["quartile"]

    # Recalculate workbook formulas with ``formulas`` and compare to peer-rank.json.
    model = formulas.ExcelModel().loads(str(xlsx_path)).finish()
    solution = model.calculate()
    prefix = f"'[{xlsx_path.name}]RANK'!"

    fund_row = entity_rows["fund"]
    assert float(_extract_scalar(solution[f"{prefix}E{fund_row}"])) == pytest.approx(
        payload["fund"]["annual_return"], abs=1e-6
    )
    for peer_name, peer_stats in payload["peers"]["complete"].items():
        row_idx = entity_rows[peer_name]
        assert float(_extract_scalar(solution[f"{prefix}E{row_idx}"])) == pytest.approx(
            peer_stats["annual_return"], abs=1e-6
        )

    for json_key, sheet_key in (
        ("rank", "rank"),
        ("percentile", "percentile"),
        ("worst_percentile", "worst_percentile"),
        ("best_percentile", "best_percentile"),
        ("worst_rank", "worst_rank"),
        ("best_rank", "best_rank"),
    ):
        row_idx = summary_rows[sheet_key]
        excel_val = float(_extract_scalar(solution[f"{prefix}B{row_idx}"]))
        assert excel_val == pytest.approx(payload["rank"][json_key], abs=1e-6)


def test_peer_rank_not_computed_below_eight_peers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fund_dir = tmp_path / "fund"
    fund_dir.mkdir()
    (fund_dir / "returns.csv").write_text(
        (WORKED_DIR / "returns.csv").read_text(encoding="utf-8"), encoding="utf-8"
    )
    # Keep only 7 complete peers.
    peer_lines = (WORKED_DIR / "peers.csv").read_text(encoding="utf-8").splitlines()
    trimmed = [",".join(line.split(",")[:8]) for line in peer_lines]
    (fund_dir / "peers.csv").write_text("\n".join(trimmed) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    code = cli.main(
        ["peer-rank", "--fund-dir", str(fund_dir), "--out", str(out_dir), "--window", "6"]
    )
    output = capsys.readouterr().out
    assert code == 2
    assert "not computed:" in output
    assert "7" in output
    assert not out_dir.exists()


def test_cli_list_includes_peer_rank(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.strip().startswith("peer-rank:") for line in lines)


def test_peer_rank_not_computed_on_missing_fund_month_or_short_window(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fund_dir = tmp_path / "fund"
    fund_dir.mkdir()
    (fund_dir / "peers.csv").write_text(
        (WORKED_DIR / "peers.csv").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (fund_dir / "returns.csv").write_text(
        "month,net_return\n"
        "2024-01,0.009\n"
        "2024-02,0.011\n"
        "2024-03,\n"
        "2024-04,0.011\n"
        "2024-05,0.009\n"
        "2024-06,0.011\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out_missing"
    code = cli.main(
        ["peer-rank", "--fund-dir", str(fund_dir), "--out", str(out_dir), "--window", "6"]
    )
    out = capsys.readouterr().out
    assert code == 2
    assert "not computed:" in out
    assert "2024-03" in out
    assert not out_dir.exists()

    # Window longer than available history.
    code_short = cli.main(
        ["peer-rank", "--fund-dir", str(WORKED_DIR), "--out", str(out_dir), "--window", "12"]
    )
    out_short = capsys.readouterr().out
    assert code_short == 2
    assert "not computed:" in out_short
    assert "2024-06" in out_short
    assert not out_dir.exists()


def test_peer_rank_alignment_as_of_and_ignored_peers() -> None:
    # Fund has 8 months; peers.csv starts one month later and includes an ignored peer.
    returns = MonthlyTable(
        ("2024-01", "2024-02", "2024-03", "2024-04", "2024-05", "2024-06", "2024-07", "2024-08"),
        {"net_return": (0.01, 0.009, 0.011, 0.009, 0.011, 0.009, 0.011, 0.02)},
    )
    peer_cols: dict[str, tuple[float | None, ...]] = {
        f"peer_{k}": (0.002 * k,) * 6 for k in range(1, 9)
    }
    peer_cols["peer_empty"] = (None,) * 6
    peers = MonthlyTable(
        ("2024-02", "2024-03", "2024-04", "2024-05", "2024-06", "2024-07"),
        peer_cols,
    )

    result = compute_peer_rank(returns, peers, window=6, as_of="2024-07")
    assert result.months == ("2024-02", "2024-03", "2024-04", "2024-05", "2024-06", "2024-07")
    assert result.ignored_peers == ("peer_empty",)
    assert result.rank == 5
    assert result.percentile == pytest.approx(50.0)


def test_peer_rank_validation_and_quartile_helpers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert quartile_for_percentile(100.0) == "top"
    assert quartile_for_percentile(75.0) == "top"
    assert quartile_for_percentile(50.0) == "second"
    assert quartile_for_percentile(25.0) == "third"
    assert quartile_for_percentile(0.0) == "bottom"

    returns = read_monthly_csv(WORKED_DIR / "returns.csv")
    peers = read_monthly_csv(WORKED_DIR / "peers.csv")
    with pytest.raises(NotComputedError, match="window must be at least 1"):
        compute_peer_rank(returns, peers, window=0)
    with pytest.raises(NotComputedError, match="2025-01"):
        compute_peer_rank(returns, peers, window=6, as_of="2025-01")

    rank = compute_peer_rank(returns, peers, window=6)
    with pytest.raises(ValueError, match="block length"):
        resample_peer_rank(rank, block=0)
    with pytest.raises(ValueError, match="resamples"):
        resample_peer_rank(rank, resamples=0)

    # CLI surfaces invalid block/resamples or missing files cleanly with exit code 2.
    code_bad_block = cli.main(
        [
            "peer-rank",
            "--fund-dir",
            str(WORKED_DIR),
            "--out",
            str(tmp_path / "bad_block"),
            "--window",
            "6",
            "--block",
            "0",
        ]
    )
    assert code_bad_block == 2
    assert "error:" in capsys.readouterr().err

    code_missing_dir = cli.main(
        [
            "peer-rank",
            "--fund-dir",
            str(tmp_path / "does_not_exist"),
            "--out",
            str(tmp_path / "out_err"),
        ]
    )
    assert code_missing_dir == 2
    assert "error:" in capsys.readouterr().err


def test_peer_rank_workbook_needs_no_array_formulas(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    exit_code = cli.main(
        [
            "peer-rank",
            "--fund-dir",
            str(WORKED_INCOMPLETE_DIR),
            "--out",
            str(out_dir),
            "--window",
            "6",
        ]
    )
    assert exit_code == 0
    assert array_formulas(out_dir / "peer-rank.xlsx") == []
