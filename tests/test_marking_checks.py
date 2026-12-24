"""Tests for the marking checks diagnostic."""

from __future__ import annotations

import json
import shutil
from argparse import Namespace
from pathlib import Path
from typing import Any

import formulas
import numpy as np
import openpyxl
import pytest

from manager_diagnostics import cli
from manager_diagnostics.inputs import read_monthly_csv
from manager_diagnostics.tools import marking_checks
from manager_diagnostics.tools.marking_checks import autocorrelations, ljung_box
from tests.workbook_rules import array_formulas

DATA_DIR = Path(__file__).resolve().parent / "data" / "marking_checks"
TOL = 1e-6


def _extract_scalar(cell: Any) -> float:
    raw = cell.value if hasattr(cell, "value") else cell
    while isinstance(raw, np.ndarray):
        raw = raw.item() if raw.size == 1 else raw.flat[0]
    return float(raw)


def _copy_example(dst: Path) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DATA_DIR / "returns.csv", dst / "returns.csv")
    shutil.copy2(DATA_DIR / "peers.csv", dst / "peers.csv")
    return dst


def test_marking_checks_ljung_box_vectors() -> None:
    series_12 = [
        0.012,
        0.015,
        0.009,
        0.011,
        -0.004,
        -0.008,
        -0.002,
        0.006,
        0.010,
        0.013,
        0.007,
        -0.001,
    ]
    rhos_3, q_3, p_3 = ljung_box(series_12, 3)
    assert rhos_3 == pytest.approx([0.520100, -0.061722, -0.464248], abs=TOL)
    assert q_3 == pytest.approx(8.218478, abs=TOL)
    assert p_3 == pytest.approx(0.041706, abs=TOL)

    rhos_1, q_1, p_1 = ljung_box(series_12, 1)
    assert rhos_1 == pytest.approx([0.520100], abs=TOL)
    assert q_1 == pytest.approx(4.131328, abs=TOL)
    assert p_1 == pytest.approx(0.042096, abs=TOL)

    table = read_monthly_csv(DATA_DIR / "returns.csv")
    fund_36 = [float(value) for value in table.column("net_return") if value is not None]
    assert len(fund_36) == 36

    fund_rhos_3, fund_q_3, fund_p_3 = ljung_box(fund_36, 3)
    assert fund_rhos_3 == pytest.approx([0.365238, -0.294715, -0.162697], abs=TOL)
    assert fund_q_3 == pytest.approx(9.806004, abs=TOL)
    assert fund_p_3 == pytest.approx(0.020289, abs=TOL)

    _, fund_q_1, fund_p_1 = ljung_box(fund_36, 1)
    assert fund_q_1 == pytest.approx(5.213978, abs=TOL)
    assert fund_p_1 == pytest.approx(0.022406, abs=TOL)

    _, fund_q_6, fund_p_6 = ljung_box(fund_36, 6)
    assert fund_q_6 == pytest.approx(14.187145, abs=TOL)
    assert fund_p_6 == pytest.approx(0.027614, abs=TOL)


def test_marking_checks_worked_example(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(DATA_DIR),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    assert code == 0

    payload = json.loads((out_dir / "marking-checks.json").read_text(encoding="utf-8"))
    assert payload["window"] == {
        "first_month": "2023-01",
        "last_month": "2025-12",
        "months": 36,
    }
    assert payload["lags"] == 3
    assert payload["alpha"] == pytest.approx(0.05)

    fund = payload["fund"]
    assert fund["autocorrelations"] == pytest.approx([0.365238, -0.294715, -0.162697], abs=TOL)
    assert fund["q"] == pytest.approx(9.806004, abs=TOL)
    assert fund["p_value"] == pytest.approx(0.020289, abs=TOL)
    assert fund["flag"] is True
    assert fund["first_lag_positive"] is True

    peers = payload["peers"]
    assert peers["status"] == "computed"
    assert peers["complete_count"] == 5
    assert peers["incomplete"] == ["P6"]
    assert peers["constant"] == []
    assert peers["flagged_count"] == 1
    assert peers["flagged_share"] == pytest.approx(0.2, abs=TOL)
    assert peers["expected_by_chance"] == pytest.approx(0.25, abs=TOL)

    expected_peers = {
        "P1": (13.508171, 0.003657, True),
        "P2": (4.749222, 0.191109, False),
        "P3": (2.814981, 0.421040, False),
        "P4": (4.849287, 0.183172, False),
        "P5": (2.676886, 0.444169, False),
    }
    rows_by_name = {row["name"]: row for row in peers["rows"]}
    assert list(rows_by_name) == ["P1", "P2", "P3", "P4", "P5"]
    for name, (exp_q, exp_p, exp_flag) in expected_peers.items():
        row = rows_by_name[name]
        assert row["q"] == pytest.approx(exp_q, abs=TOL)
        assert row["p_value"] == pytest.approx(exp_p, abs=TOL)
        assert row["flag"] is exp_flag


def test_marking_checks_workbook_agrees_with_python(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(DATA_DIR),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    assert code == 0

    xlsx_path = out_dir / "marking-checks.xlsx"
    json_path = out_dir / "marking-checks.json"
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    book = openpyxl.load_workbook(xlsx_path, data_only=False)
    assert book.sheetnames == ["data", "checks", "summary"]
    assert book.vba_archive is None

    ws_checks = book["checks"]
    ws_summary = book["summary"]

    model = formulas.ExcelModel().loads(str(xlsx_path)).finish()
    solution = model.calculate()
    checks_prefix = f"'[{xlsx_path.name}]CHECKS'!"
    summary_prefix = f"'[{xlsx_path.name}]SUMMARY'!"

    # Check fund (row 2) and every complete peer (rows 3..7) on the checks sheet.
    expected_rows: list[tuple[str, dict[str, Any]]] = [("fund", payload["fund"])]
    expected_rows.extend((row["name"], row) for row in payload["peers"]["rows"])

    for row_idx, (series_name, expected) in enumerate(expected_rows, start=2):
        assert ws_checks.cell(row_idx, 1).value == series_name
        for col_letter, expected_value in (
            ("H", expected["q"]),
            ("I", expected["p_value"]),
            ("J", 1.0 if expected["flag"] else 0.0),
        ):
            raw = ws_checks[f"{col_letter}{row_idx}"].value
            assert isinstance(raw, str) and raw.startswith("=")
            excel_value = _extract_scalar(solution[f"{checks_prefix}{col_letter}{row_idx}"])
            assert excel_value == pytest.approx(expected_value, abs=TOL)

    # Check every computed number on the summary sheet.
    summary_expected: dict[str, float] = {
        "fund_q": payload["fund"]["q"],
        "fund_p_value": payload["fund"]["p_value"],
        "fund_flag": 1.0 if payload["fund"]["flag"] else 0.0,
        "fund_rho_1": payload["fund"]["autocorrelations"][0],
        "fund_first_lag_positive": 1.0 if payload["fund"]["first_lag_positive"] else 0.0,
        "complete_peers": float(payload["peers"]["complete_count"]),
        "flagged_peers": float(payload["peers"]["flagged_count"]),
        "flagged_share": float(payload["peers"]["flagged_share"]),
        "expected_by_chance": float(payload["peers"]["expected_by_chance"]),
        "window_months": float(payload["window"]["months"]),
    }

    summary_rows: dict[str, int] = {
        str(ws_summary.cell(row_idx, 1).value): row_idx
        for row_idx in range(2, ws_summary.max_row + 1)
        if ws_summary.cell(row_idx, 1).value is not None
    }
    assert ws_summary[f"B{summary_rows['alpha']}"].value == pytest.approx(payload["alpha"])

    for metric, expected_value in summary_expected.items():
        row_idx = summary_rows[metric]
        raw = ws_summary[f"B{row_idx}"].value
        assert isinstance(raw, str) and raw.startswith("="), f"summary!B{row_idx} ({metric})"
        excel_value = _extract_scalar(solution[f"{summary_prefix}B{row_idx}"])
        assert excel_value == pytest.approx(expected_value, abs=TOL)


def test_marking_checks_workbook_needs_no_array_formulas(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(DATA_DIR),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    assert code == 0
    assert array_formulas(out_dir / "marking-checks.xlsx") == []


def test_marking_checks_not_computed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # 1. Default window of 60 on the 36-month example.
    out_default = tmp_path / "out_default"
    code = cli.main(["marking-checks", "--fund-dir", str(DATA_DIR), "--out", str(out_default)])
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_default.exists()

    # 2. Empty net_return inside the window (must name the month).
    missing_dir = _copy_example(tmp_path / "missing_month")
    lines = (missing_dir / "returns.csv").read_text(encoding="utf-8").splitlines()
    lines[10] = "2023-10,"
    (missing_dir / "returns.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    out_missing = tmp_path / "out_missing"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(missing_dir),
            "--out",
            str(out_missing),
            "--window",
            "36",
        ]
    )
    output = capsys.readouterr().out
    assert code == 2
    assert output.startswith("not computed:")
    assert "2023-10" in output
    assert not out_missing.exists()

    # 3. Fund series that does not vary.
    const_dir = _copy_example(tmp_path / "const_fund")
    const_lines = ["month,net_return"] + [f"{line.split(',')[0]},0.01" for line in lines[1:]]
    (const_dir / "returns.csv").write_text("\n".join(const_lines) + "\n", encoding="utf-8")
    out_const = tmp_path / "out_const"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(const_dir),
            "--out",
            str(out_const),
            "--window",
            "36",
        ]
    )
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_const.exists()

    # 4. --lags 7.
    out_lags = tmp_path / "out_lags"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(DATA_DIR),
            "--out",
            str(out_lags),
            "--window",
            "36",
            "--lags",
            "7",
        ]
    )
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_lags.exists()

    # 5. --alpha 1.
    out_alpha = tmp_path / "out_alpha"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(DATA_DIR),
            "--out",
            str(out_alpha),
            "--window",
            "36",
            "--alpha",
            "1",
        ]
    )
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_alpha.exists()

    # 6. Missing returns.csv and missing net_return column.
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    out_empty = tmp_path / "out_empty"
    assert cli.main(["marking-checks", "--fund-dir", str(empty_dir), "--out", str(out_empty)]) == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_empty.exists()

    no_net_dir = tmp_path / "no_net"
    no_net_dir.mkdir()
    gross_lines = ["month,gross_return"] + lines[1:]
    (no_net_dir / "returns.csv").write_text("\n".join(gross_lines) + "\n", encoding="utf-8")
    out_no_net = tmp_path / "out_no_net"
    assert (
        cli.main(
            [
                "marking-checks",
                "--fund-dir",
                str(no_net_dir),
                "--out",
                str(out_no_net),
                "--window",
                "36",
            ]
        )
        == 2
    )
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_no_net.exists()


def test_marking_checks_without_peers(tmp_path: Path) -> None:
    fund_dir = tmp_path / "fund_only"
    fund_dir.mkdir()
    shutil.copy2(DATA_DIR / "returns.csv", fund_dir / "returns.csv")

    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(fund_dir),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    assert code == 0

    payload = json.loads((out_dir / "marking-checks.json").read_text(encoding="utf-8"))
    assert payload["fund"]["q"] == pytest.approx(9.806004, abs=TOL)
    assert payload["fund"]["p_value"] == pytest.approx(0.020289, abs=TOL)
    assert payload["fund"]["flag"] is True
    assert payload["fund"]["first_lag_positive"] is True

    peers = payload["peers"]
    assert peers["status"] == "not computed"
    assert isinstance(peers["reason"], str) and peers["reason"]
    assert peers["complete_count"] == 0
    assert peers["flagged_count"] is None
    assert peers["flagged_share"] is None
    assert peers["expected_by_chance"] is None
    assert peers["rows"] == []

    xlsx_path = out_dir / "marking-checks.xlsx"
    assert array_formulas(xlsx_path) == []
    book = openpyxl.load_workbook(xlsx_path, data_only=False)
    ws_summary = book["summary"]
    summary_map = {
        str(ws_summary.cell(row_idx, 1).value): ws_summary.cell(row_idx, 2).value
        for row_idx in range(2, ws_summary.max_row + 1)
        if ws_summary.cell(row_idx, 1).value is not None
    }
    assert "complete_peers" not in summary_map
    assert "flagged_peers" not in summary_map
    assert "flagged_share" not in summary_map
    assert "expected_by_chance" not in summary_map
    peer_text = str(summary_map["peers"])
    assert peer_text.startswith("not computed:")
    assert peers["reason"] in peer_text

    # Confirm workbook without peers still recalculates fund cells cleanly.
    model = formulas.ExcelModel().loads(str(xlsx_path)).finish()
    solution = model.calculate()
    summary_prefix = f"'[{xlsx_path.name}]SUMMARY'!"
    assert _extract_scalar(solution[f"{summary_prefix}B3"]) == pytest.approx(9.806004, abs=TOL)
    assert _extract_scalar(solution[f"{summary_prefix}B4"]) == pytest.approx(0.020289, abs=TOL)


def test_marking_checks_leaves_out_constant_and_refuses_unsafe_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Add a constant peer (all 0.01) and confirm it is listed under constant and not counted.
    const_dir = _copy_example(tmp_path / "with_const_peer")
    peer_lines = (const_dir / "peers.csv").read_text(encoding="utf-8").splitlines()
    updated = [f"{peer_lines[0]},P_CONST"] + [f"{line},0.01" for line in peer_lines[1:]]
    (const_dir / "peers.csv").write_text("\n".join(updated) + "\n", encoding="utf-8")

    out_const = tmp_path / "out_const"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(const_dir),
            "--out",
            str(out_const),
            "--window",
            "36",
        ]
    )
    assert code == 0
    payload = json.loads((out_const / "marking-checks.json").read_text(encoding="utf-8"))
    assert payload["peers"]["complete_count"] == 5
    assert payload["peers"]["constant"] == ["P_CONST"]
    assert payload["peers"]["incomplete"] == ["P6"]
    assert "P_CONST" not in [row["name"] for row in payload["peers"]["rows"]]

    # 2. Rename a peer column to =P1 and confirm exit code 2 with a message naming the column.
    unsafe_dir = _copy_example(tmp_path / "unsafe_peer")
    unsafe_lines = (unsafe_dir / "peers.csv").read_text(encoding="utf-8").splitlines()
    unsafe_lines[0] = unsafe_lines[0].replace(",P1,", ",=P1,")
    (unsafe_dir / "peers.csv").write_text("\n".join(unsafe_lines) + "\n", encoding="utf-8")

    out_unsafe = tmp_path / "out_unsafe"
    code_unsafe = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(unsafe_dir),
            "--out",
            str(out_unsafe),
            "--window",
            "36",
        ]
    )
    output = capsys.readouterr().out
    assert code_unsafe == 2
    assert output.startswith("not computed:")
    assert "=P1" in output
    assert not out_unsafe.exists()


def test_cli_list_includes_marking_checks(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.strip().startswith("marking-checks:") for line in lines)


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "x" * 41,
        "bad/name",
        "P1+P2",
        "p1",  # duplicate ignoring case with P1
    ],
)
def test_marking_checks_refuses_other_invalid_peer_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], bad_name: str
) -> None:
    fund_dir = _copy_example(tmp_path / "bad_peer")
    peer_lines = (fund_dir / "peers.csv").read_text(encoding="utf-8").splitlines()
    if bad_name == "p1":
        updated = [f"{peer_lines[0]},p1"] + [f"{line},0.005" for line in peer_lines[1:]]
    else:
        updated = [peer_lines[0].replace(",P2,", f",{bad_name},")] + peer_lines[1:]
    (fund_dir / "peers.csv").write_text("\n".join(updated) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(fund_dir),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    output = capsys.readouterr().out
    assert code == 2
    assert output.startswith("not computed:")
    assert bad_name in output
    assert not out_dir.exists()


def test_marking_checks_keeps_whole_numbers_exact_and_rejects_bad_options(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A 64-bit whole number above 2^53 stays exact in the error message (never rounded via float).
    out_big = tmp_path / "out_big"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(DATA_DIR),
            "--out",
            str(out_big),
            "--window",
            "9007199254740993",
        ]
    )
    output = capsys.readouterr().out
    assert code == 2
    assert output.startswith("not computed:")
    assert "9007199254740993" in output
    assert not out_big.exists()

    # Non-whole or out-of-range CLI options give not computed and exit code 2.
    bad_arg_sets = (
        ["--window", "35"],
        ["--window", "36.5"],
        ["--window", "abc"],
        ["--window", "36", "--lags", "0"],
        ["--window", "36", "--lags", "2.5"],
        ["--window", "36", "--alpha", "0"],
        ["--window", "36", "--alpha", "-0.05"],
        ["--window", "36", "--alpha", "nan"],
        ["--window", "36", "--alpha", "inf"],
        ["--window", "36", "--alpha", "abc"],
    )
    for idx, extra in enumerate(bad_arg_sets):
        out_bad = tmp_path / f"out_bad_{idx}"
        code_bad = cli.main(
            ["marking-checks", "--fund-dir", str(DATA_DIR), "--out", str(out_bad), *extra]
        )
        assert code_bad == 2, extra
        assert capsys.readouterr().out.startswith("not computed:"), extra
        assert not out_bad.exists()

    # Direct Namespace calls with bool or float for whole numbers are also refused.
    for kwargs in (
        {"window": True, "lags": 3, "alpha": 0.05},
        {"window": 36.5, "lags": 3, "alpha": 0.05},
        {"window": 36, "lags": False, "alpha": 0.05},
        {"window": 36, "lags": 3, "alpha": True},
        {"window": 36, "lags": 3, "alpha": None},
    ):
        out_ns = tmp_path / "out_ns"
        code_ns = marking_checks.run(Namespace(fund_dir=DATA_DIR, out=out_ns, **kwargs))
        assert code_ns == 2
        assert capsys.readouterr().out.startswith("not computed:")
        assert not out_ns.exists()


@pytest.mark.parametrize("target", ["returns.csv", "peers.csv"])
def test_marking_checks_wrongly_encoded_file_is_not_computed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    fund_dir = _copy_example(tmp_path / f"bad_enc_{target}")
    original = (fund_dir / target).read_text(encoding="utf-8")
    (fund_dir / target).write_bytes(original.encode("utf-16"))

    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(fund_dir),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out_dir.exists()


def test_marking_checks_no_complete_peers_writes_fund_result(tmp_path: Path) -> None:
    fund_dir = _copy_example(tmp_path / "no_complete")
    lines = (fund_dir / "returns.csv").read_text(encoding="utf-8").splitlines()
    # One incomplete peer (missing first month) and one constant peer.
    peer_rows = ["month,P_INC,P_CONST"]
    for idx, line in enumerate(lines[1:]):
        month = line.split(",")[0]
        p_inc = "" if idx == 0 else "0.01"
        peer_rows.append(f"{month},{p_inc},0.005")
    (fund_dir / "peers.csv").write_text("\n".join(peer_rows) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(fund_dir),
            "--out",
            str(out_dir),
            "--window",
            "36",
        ]
    )
    assert code == 0
    payload = json.loads((out_dir / "marking-checks.json").read_text(encoding="utf-8"))
    assert payload["peers"]["status"] == "not computed"
    assert payload["peers"]["incomplete"] == ["P_INC"]
    assert payload["peers"]["constant"] == ["P_CONST"]
    assert payload["peers"]["complete_count"] == 0
    assert payload["peers"]["flagged_count"] is None

    book = openpyxl.load_workbook(out_dir / "marking-checks.xlsx", data_only=False)
    ws_summary = book["summary"]
    values = {
        str(ws_summary.cell(r, 1).value): ws_summary.cell(r, 2).value
        for r in range(2, ws_summary.max_row + 1)
        if ws_summary.cell(r, 1).value is not None
    }
    assert str(values["peers"]).startswith("not computed:")


def test_marking_checks_pure_function_guards_and_negative_first_lag() -> None:
    with pytest.raises(ValueError, match="lags"):
        autocorrelations([0.01, 0.02, 0.03], 0)
    with pytest.raises(ValueError, match="lags"):
        autocorrelations([0.01, 0.02, 0.03], True)
    with pytest.raises(ValueError, match="series length"):
        autocorrelations([0.01, 0.02], 2)
    with pytest.raises(ValueError, match="finite"):
        autocorrelations([0.01, float("nan"), 0.02], 1)
    with pytest.raises(ValueError, match="does not vary"):
        autocorrelations([0.01] * 36, 3)

    alternating = [0.02 if i % 2 == 0 else -0.02 for i in range(36)]
    rhos, q_val, p_val = ljung_box(alternating, 1)
    assert rhos[0] < 0.0
    assert q_val > 0.0
    assert p_val < 0.05


def test_marking_checks_uses_the_last_months_and_recalculates_other_settings(
    tmp_path: Path,
) -> None:
    """A file longer than the window, six lags and another alpha: still the last 36 months."""
    fund_dir = _copy_example(tmp_path / "fund")
    example = (DATA_DIR / "returns.csv").read_text(encoding="utf-8").splitlines()
    earlier = [f"2022-{month:02d},{0.09 if month % 2 else -0.09}" for month in range(1, 13)]
    (fund_dir / "returns.csv").write_text(
        "\n".join([example[0], *earlier, *example[1:]]) + "\n", encoding="utf-8"
    )
    out_dir = tmp_path / "out"
    code = cli.main(
        [
            "marking-checks",
            "--fund-dir",
            str(fund_dir),
            "--out",
            str(out_dir),
            "--window",
            "36",
            "--lags",
            "6",
            "--alpha",
            "0.2",
        ]
    )
    assert code == 0

    payload = json.loads((out_dir / "marking-checks.json").read_text(encoding="utf-8"))
    assert payload["window"] == {"first_month": "2023-01", "last_month": "2025-12", "months": 36}
    assert payload["lags"] == 6
    assert payload["alpha"] == pytest.approx(0.2)
    # The fund's six-lag numbers on the 36-month example; the twelve earlier months are ignored.
    assert payload["fund"]["q"] == pytest.approx(14.187145, abs=TOL)
    assert payload["fund"]["p_value"] == pytest.approx(0.027614, abs=TOL)
    assert payload["peers"]["complete_count"] == 5
    for row in payload["peers"]["rows"]:
        assert len(row["autocorrelations"]) == 6
        assert row["flag"] == (row["p_value"] < 0.2)
    assert payload["peers"]["expected_by_chance"] == pytest.approx(1.0)

    xlsx_path = out_dir / "marking-checks.xlsx"
    assert array_formulas(xlsx_path) == []
    book = openpyxl.load_workbook(xlsx_path, data_only=False)
    assert book["data"]["A2"].value == "2023-01"
    ws_checks = book["checks"]
    headers = [ws_checks.cell(1, col).value for col in range(1, ws_checks.max_column + 1)]
    assert headers[4:10] == [f"rho_{lag}" for lag in range(1, 7)]
    solution = formulas.ExcelModel().loads(str(xlsx_path)).finish().calculate()
    prefix = f"'[{xlsx_path.name}]CHECKS'!"

    expected_rows: list[tuple[str, dict[str, Any]]] = [("fund", payload["fund"])]
    expected_rows.extend((row["name"], row) for row in payload["peers"]["rows"])
    for row_idx, (series_name, expected) in enumerate(expected_rows, start=2):
        assert ws_checks.cell(row_idx, 1).value == series_name
        wanted = [
            *expected["autocorrelations"],
            expected["q"],
            expected["p_value"],
            1.0 if expected["flag"] else 0.0,
        ]
        for offset, expected_value in enumerate(wanted):
            cell = ws_checks.cell(row_idx, 5 + offset)
            assert isinstance(cell.value, str) and cell.value.startswith("=")
            excel_value = _extract_scalar(solution[f"{prefix}{cell.coordinate}"])
            assert excel_value == pytest.approx(expected_value, abs=TOL)


def test_marking_checks_refuses_a_number_too_long_to_convert(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    for option in ("--window", "--lags"):
        code = cli.main(
            [
                "marking-checks",
                "--fund-dir",
                str(DATA_DIR),
                "--out",
                str(out_dir),
                option,
                "9" * 5000,
            ]
        )
        printed = capsys.readouterr().out
        assert code == 2
        assert printed.startswith("not computed:")
        assert len(printed) < 200
        assert not out_dir.exists()


def test_marking_checks_output_path_that_is_a_file_is_not_computed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked = tmp_path / "out"
    blocked.write_text("already here", encoding="utf-8")
    code = cli.main(
        ["marking-checks", "--fund-dir", str(DATA_DIR), "--out", str(blocked), "--window", "36"]
    )
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed: cannot write the output files")
    assert blocked.read_text(encoding="utf-8") == "already here"
