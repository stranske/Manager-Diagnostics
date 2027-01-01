"""Tests for the fee replay diagnostic."""

from __future__ import annotations

import json
import re
from argparse import Namespace
from pathlib import Path

import formulas
import numpy as np
import pytest
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell

from manager_diagnostics import cli
from manager_diagnostics.inputs import InputError, read_monthly_csv
from manager_diagnostics.tools import fee_replay

DATA = Path(__file__).parent / "data" / "fee_replay"
DATA_VARIED = Path(__file__).parent / "data" / "fee_replay_varied"
TOL = 1e-6
SUMMARY_LABELS = (
    "total_management_fee",
    "total_incentive_fee",
    "ending_net_nav",
    "annualized_gross_return",
    "annualized_net_return",
    "fee_drag",
    "gain_to_high_water_mark",
)


def _default_terms(**overrides: object) -> dict[str, object]:
    terms: dict[str, object] = {
        "name": "test",
        "management_fee_rate": 0.0,
        "performance_fee_rate": 0.20,
        "hurdle_rate": 0.0,
        "high_water_mark": True,
        "crystallisation_months": 1,
    }
    terms.update(overrides)
    return terms


def _scalar(cell: object) -> float:
    value = cell.value[0]  # type: ignore[attr-defined]
    if isinstance(value, np.ndarray):
        return float(value.flat[0])
    return float(value)


def _assert_close(actual: float, expected: float) -> None:
    assert abs(actual - expected) < TOL


def test_fee_replay_vectors() -> None:
    g1 = [0.10, -0.10, 0.10]
    base = _default_terms()

    rows = fee_replay.replay_fees(g1, base)
    for row, paid, nav in zip(rows, [2.0, 0.0, 0.0], [108.0, 97.2, 106.92], strict=True):
        _assert_close(row["paid"], paid)
        _assert_close(row["net_nav"], nav)

    rows = fee_replay.replay_fees(g1, _default_terms(high_water_mark=False))
    for row, paid, nav in zip(rows, [2.0, 0.0, 1.944], [108.0, 97.2, 104.976], strict=True):
        _assert_close(row["paid"], paid)
        _assert_close(row["net_nav"], nav)

    rows = fee_replay.replay_fees(g1, _default_terms(crystallisation_months=3))
    for row, paid in zip(rows, [0.0, 0.0, 1.78], strict=True):
        _assert_close(row["paid"], paid)
    _assert_close(rows[0]["net_nav"], 108.0)
    _assert_close(rows[1]["net_nav"], 99.0)
    _assert_close(rows[2]["net_nav"], 107.12)
    for row, nr in zip(rows, [0.08, -0.083333, 0.082020], strict=True):
        _assert_close(row["net_return"], nr)

    rows = fee_replay.replay_fees(
        [0.0] * 12,
        _default_terms(management_fee_rate=0.012, performance_fee_rate=0.0),
    )
    _assert_close(rows[0]["net_nav"], 99.9)
    _assert_close(rows[11]["net_nav"], 98.806578)
    _assert_close(sum(r["management_fee"] for r in rows), 1.193421)

    rows = fee_replay.replay_fees(
        [0.01] * 12,
        _default_terms(
            performance_fee_rate=0.20,
            hurdle_rate=0.06,
            crystallisation_months=12,
        ),
    )
    _assert_close(rows[5]["net_nav"], 105.521612)
    _assert_close(rows[11]["paid"], 1.336501)
    _assert_close(rows[11]["net_nav"], 111.346002)

    g5 = [0.02] * 12 + [-0.015] * 12 + [0.01] * 12
    rows = fee_replay.replay_fees(g5, _default_terms(crystallisation_months=12))
    for paid, index in zip([5.364836, 0.0, 0.0], [11, 23, 35], strict=True):
        _assert_close(rows[index]["paid"], paid)
    _assert_close(rows[-1]["net_nav"], 114.162161)
    _assert_close(rows[-1]["high_water_mark"], 121.459344)
    _assert_close(rows[-1]["high_water_mark"] / rows[-1]["net_nav"] - 1, 0.063919)

    rows = fee_replay.replay_fees(
        g5,
        _default_terms(crystallisation_months=12, high_water_mark=False),
    )
    _assert_close(rows[-1]["net_nav"], 111.592353)
    for paid, index in zip([5.364836, 0.0, 2.569808], [11, 23, 35], strict=True):
        _assert_close(rows[index]["paid"], paid)

    v6_gross = [
        x / 100.0
        for x in [3, -2, 4, 1, -5, 2, 3, -1, 2, 4, -3, 5, -6, -4, 3, 5, 2, 4, 1, 3, -2, 2, 3, 1]
    ]
    class_a = _default_terms(
        name="A",
        management_fee_rate=0.012,
        performance_fee_rate=0.20,
        crystallisation_months=12,
    )
    rows_a = fee_replay.replay_fees(v6_gross, class_a)
    summary_a = fee_replay.summarize_class(v6_gross, rows_a)
    _assert_close(rows_a[11]["net_nav"], 109.482030)
    _assert_close(rows_a[23]["net_nav"], 118.828497)
    _assert_close(rows_a[11]["paid"], 2.370507)
    _assert_close(rows_a[23]["paid"], 2.336617)
    _assert_close(summary_a["total_management_fee"], 2.569695)
    _assert_close(summary_a["total_incentive_fee"], 4.707124)
    _assert_close(summary_a["annualized_gross_return"], 0.125915)
    _assert_close(summary_a["annualized_net_return"], 0.090085)
    _assert_close(summary_a["fee_drag"], 0.035830)

    class_b = _default_terms(
        name="B",
        management_fee_rate=0.018,
        performance_fee_rate=0.15,
        crystallisation_months=12,
    )
    rows_b = fee_replay.replay_fees(v6_gross, class_b)
    summary_b = fee_replay.summarize_class(v6_gross, rows_b)
    _assert_close(summary_b["ending_net_nav"], 118.832465)
    _assert_close(summary_b["total_management_fee"], 3.844280)
    _assert_close(summary_b["total_incentive_fee"], 3.323376)
    _assert_close(summary_b["annualized_net_return"], 0.090103)

    rows = fee_replay.replay_fees([0.05, -0.08, 0.01], base)
    for row, nav in zip(rows, [104.0, 95.68, 96.6368], strict=True):
        _assert_close(row["net_nav"], nav)
    _assert_close(rows[-1]["high_water_mark"] / rows[-1]["net_nav"] - 1, 0.076195)


_RANGE_IN_FORMULA = re.compile(
    r"(?:'[^']+'!)?\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+",
    re.IGNORECASE,
)
_OPS = frozenset("+-*/^<>=")


def _formula_applies_operator_to_range(formula: str) -> bool:
    if not isinstance(formula, str) or not formula.startswith("="):
        return False
    body = formula[1:]
    for match in _RANGE_IN_FORMULA.finditer(body):
        start, end = match.start(), match.end()
        index = start - 1
        while index >= 0 and body[index] in " \t":
            index -= 1
        if index >= 0 and body[index] in _OPS:
            return True
        index = start - 1
        while index >= 0 and (body[index].isdigit() or body[index] in "."):
            index -= 1
        if index >= 0 and body[index] in _OPS:
            return True
        index = end
        while index < len(body) and body[index] in " \t":
            index += 1
        if index < len(body) and body[index] in _OPS:
            return True
    return False


def _formula_cells(workbook_path: Path) -> dict[str, Cell]:
    book = load_workbook(workbook_path)
    cells: dict[str, Cell] = {}
    for sheet in book.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cells[f"{sheet.title}!{cell.coordinate}"] = cell
    return cells


def _assert_workbook_agrees_with_python(fund_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert fee_replay.run(Namespace(fund_dir=fund_dir, out=out)) == 0
    payload = json.loads((out / "fee-replay.json").read_text(encoding="utf-8"))
    workbook_path = out / "fee-replay.xlsx"
    formula_cells = _formula_cells(workbook_path)

    model = formulas.ExcelModel().loads(str(workbook_path)).finish()
    solution = model.calculate()

    for class_index, sheet_name in enumerate(("A", "B")):
        class_payload = payload["classes"][class_index]
        for month_index, month_row in enumerate(class_payload["monthly"]):
            row = 8 + month_index
            key = f"'[fee-replay.xlsx]{sheet_name}'!J{row}"
            assert key in solution
            assert f"{sheet_name}!J{row}" in formula_cells
            _assert_close(_scalar(solution[key]), month_row["net_nav"])
            accrual_key = f"'[fee-replay.xlsx]{sheet_name}'!F{row}"
            paid_key = f"'[fee-replay.xlsx]{sheet_name}'!G{row}"
            assert f"{sheet_name}!F{row}" in formula_cells
            assert f"{sheet_name}!G{row}" in formula_cells
            _assert_close(_scalar(solution[accrual_key]), month_row["accrual"])
            _assert_close(_scalar(solution[paid_key]), month_row["paid"])
        crystallisation = class_payload["terms"]["crystallisation_months"]
        crystallised_row = 7 + crystallisation
        crystallised = class_payload["monthly"][crystallisation - 1]
        assert crystallised["accrual"] == 0.0
        assert _scalar(solution[f"'[fee-replay.xlsx]{sheet_name}'!F{crystallised_row}"]) == 0.0

    summary_sections = (
        (payload["classes"][0]["summary"], range(2, 9)),
        (payload["classes"][1]["summary"], range(10, 17)),
        (payload["class_b_minus_a"], range(18, 25)),
    )
    for section_payload, rows in summary_sections:
        for label, row in zip(SUMMARY_LABELS, rows, strict=True):
            key = f"'[fee-replay.xlsx]SUMMARY'!B{row}"
            cell_key = f"summary!B{row}"
            assert key in solution
            assert cell_key in formula_cells
            assert str(formula_cells[cell_key].value).startswith("=")
            _assert_close(_scalar(solution[key]), section_payload[label])


def test_fee_replay_workbook_agrees_with_python(tmp_path: Path) -> None:
    # V6 inputs: A 1.2%/20%/12 months, B 1.8%/15%/12 months.
    _assert_workbook_agrees_with_python(DATA, tmp_path)


def test_fee_replay_workbook_agrees_with_python_varied_terms(tmp_path: Path) -> None:
    # Class B: hurdle 6%, no high-water mark, crystallisation every 3 months.
    _assert_workbook_agrees_with_python(DATA_VARIED, tmp_path)


@pytest.mark.parametrize(
    "month_offset", [-1, -2, 0], ids=["final-month", "prior-month", "first-month"]
)
def test_fee_replay_workbook_recalculates_both_classes_after_one_return_edit(
    tmp_path: Path, month_offset: int
) -> None:
    assert fee_replay.run(Namespace(fund_dir=DATA, out=tmp_path)) == 0
    workbook_path = tmp_path / "fee-replay.xlsx"
    returns = read_monthly_csv(DATA / "returns.csv")
    months = returns.months
    gross = [float(value) for value in returns.column("gross_return") if value is not None]
    terms = fee_replay.load_terms(DATA / "terms.json")
    expected_initial = fee_replay.build_output(months, gross, terms)
    month_index = range(len(months))[month_offset]
    edited_gross = gross.copy()
    edited_gross[month_index] += 0.0125
    expected_edited = fee_replay.build_output(months, edited_gross, terms)
    initial = formulas.ExcelModel().loads(str(workbook_path)).finish().calculate()

    workbook = load_workbook(workbook_path)
    summary = workbook["summary"]
    input_row = month_index + 2
    assert summary["E1"].value == "Shared gross return"
    assert summary[f"D{input_row}"].value == months[month_index]
    input_cell = summary[f"E{input_row}"]
    _assert_close(input_cell.value, gross[month_index])
    input_cell.value = edited_gross[month_index]
    workbook.save(workbook_path)
    workbook.close()

    edited = formulas.ExcelModel().loads(str(workbook_path)).finish().calculate()

    month_row = month_index + 8
    ending_row = len(months) + 7
    class_cells = {}
    for class_index, sheet_name in enumerate(("A", "B")):
        initial_nav = expected_initial["classes"][class_index]["summary"]["ending_net_nav"]
        expected_nav = expected_edited["classes"][class_index]["summary"]["ending_net_nav"]
        class_cells[f"'[fee-replay.xlsx]{sheet_name}'!B{month_row}"] = (
            gross[month_index],
            edited_gross[month_index],
        )
        class_cells[f"'[fee-replay.xlsx]{sheet_name}'!J{ending_row}"] = initial_nav, expected_nav

    unchanged = {}
    for key in class_cells:
        before = _scalar(initial[key])
        after = _scalar(edited[key])
        if abs(after - before) <= TOL:
            unchanged[key] = before
    assert (
        not unchanged
    ), f"Class return or ending NAV cells did not respond to the edit: {unchanged}"
    for key, (expected_before, expected_after) in class_cells.items():
        _assert_close(_scalar(initial[key]), expected_before)
        _assert_close(_scalar(edited[key]), expected_after)

    for sheet_name in ("A", "B"):
        for row, expected_return in enumerate(edited_gross, start=8):
            key = f"'[fee-replay.xlsx]{sheet_name}'!B{row}"
            assert _scalar(edited[key]) == pytest.approx(expected_return, abs=TOL, rel=0), key

    summary_sections = (
        (expected_initial["classes"][0]["summary"], expected_edited["classes"][0]["summary"], 2),
        (expected_initial["classes"][1]["summary"], expected_edited["classes"][1]["summary"], 10),
        (expected_initial["class_b_minus_a"], expected_edited["class_b_minus_a"], 18),
    )
    for initial_section, edited_section, start_row in summary_sections:
        for row, label in enumerate(SUMMARY_LABELS, start=start_row):
            key = f"'[fee-replay.xlsx]SUMMARY'!B{row}"
            before = _scalar(initial[key])
            after = _scalar(edited[key])
            _assert_close(before, initial_section[label])
            _assert_close(after, edited_section[label])
            if label == "ending_net_nav":
                assert abs(after - before) > TOL, f"{key} stayed at {before}"


def test_fee_replay_workbook_clears_accrual_when_incentive_is_paid(tmp_path: Path) -> None:
    """Regression for PR #6 review: paid monthly incentive must not leave accrual outstanding in xlsx."""
    terms = _default_terms(
        name="A",
        management_fee_rate=0.0,
        performance_fee_rate=0.20,
        crystallisation_months=1,
    )
    gross = [0.10]
    expected = fee_replay.replay_fees(gross, terms)[0]
    _assert_close(expected["accrual"], 0.0)
    _assert_close(expected["paid"], 2.0)
    _assert_close(expected["net_nav"], 108.0)

    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "returns.csv").write_text("month,gross_return\n2024-01,0.10\n", encoding="utf-8")
    (fund / "terms.json").write_text(json.dumps({"classes": [terms]}), encoding="utf-8")
    out = tmp_path / "out"
    assert fee_replay.run(Namespace(fund_dir=fund, out=out)) == 0

    payload_month = json.loads((out / "fee-replay.json").read_text(encoding="utf-8"))["classes"][0][
        "monthly"
    ][0]
    _assert_close(payload_month["accrual"], expected["accrual"])
    _assert_close(payload_month["paid"], expected["paid"])
    _assert_close(payload_month["net_nav"], expected["net_nav"])

    workbook_path = out / "fee-replay.xlsx"
    formula_cells = _formula_cells(workbook_path)
    accrual_formula = str(formula_cells["A!F8"].value)
    paid_formula = str(formula_cells["A!G8"].value)
    # fee_replay.py lines ~279–287: accrual must be 0 on crystallisation, not p*MAX(...) always.
    assert accrual_formula.startswith("=IF(MOD(ROW()-7,")
    assert "=0,0," in accrual_formula
    assert paid_formula.startswith("=IF(MOD(ROW()-7,")
    assert "F8" not in paid_formula  # pre-#22 used G=IF(...,F{row},0) and left F at full accrual

    model = formulas.ExcelModel().loads(str(workbook_path)).finish()
    solution = model.calculate()
    row = 8
    _assert_close(_scalar(solution[f"'[fee-replay.xlsx]A'!F{row}"]), expected["accrual"])
    _assert_close(_scalar(solution[f"'[fee-replay.xlsx]A'!G{row}"]), expected["paid"])
    _assert_close(_scalar(solution[f"'[fee-replay.xlsx]A'!J{row}"]), expected["net_nav"])


def test_fee_replay_workbook_rounds_fee_ties_like_python(tmp_path: Path) -> None:
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "returns.csv").write_text(
        "month,gross_return\n"
        + "".join(f"2024-{month:02d},0.001953125\n" for month in range(1, 13)),
        encoding="utf-8",
    )
    terms = {
        "name": "A",
        "management_fee_rate": 0.0234375,
        "performance_fee_rate": 0,
        "hurdle_rate": 0,
        "high_water_mark": True,
        "crystallisation_months": 12,
    }
    (fund / "terms.json").write_text(json.dumps({"classes": [terms]}), encoding="utf-8")
    out = tmp_path / "out"
    assert fee_replay.run(Namespace(fund_dir=fund, out=out)) == 0
    payload = json.loads((out / "fee-replay.json").read_text(encoding="utf-8"))
    # Each monthly fee is exactly 0.1953125; Excel ROUND gives 0.195313 (not 0.195312).
    _assert_close(payload["classes"][0]["summary"]["total_management_fee"], 2.343756)
    model = formulas.ExcelModel().loads(str(out / "fee-replay.xlsx")).finish()
    solution = model.calculate()
    _assert_close(
        _scalar(solution["'[fee-replay.xlsx]SUMMARY'!B2"]),
        payload["classes"][0]["summary"]["total_management_fee"],
    )


def test_fee_replay_workbook_needs_no_array_formulas(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert fee_replay.run(Namespace(fund_dir=DATA, out=out)) == 0
    workbook_path = out / "fee-replay.xlsx"
    for ref, cell in _formula_cells(workbook_path).items():
        formula = str(cell.value)
        assert not _formula_applies_operator_to_range(formula), ref


def test_fee_replay_not_computed_without_gross(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "returns.csv").write_text(
        "month,net_return\n2024-01,0.01\n2024-02,0.02\n",
        encoding="utf-8",
    )
    (fund / "terms.json").write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "A",
                        "management_fee_rate": 0.01,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = fee_replay.run(Namespace(fund_dir=fund, out=out))
    assert code == 2
    assert "not computed:" in capsys.readouterr().out
    assert not (out / "fee-replay.xlsx").exists()
    assert not (out / "fee-replay.json").exists()


def test_fee_replay_list_includes_command() -> None:
    found = cli.discover_tools()
    assert "fee-replay" in found
    text = cli.format_tool_list(found)
    assert "fee-replay:" in text


def test_fee_replay_terms_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="performance_fee_rate must be less than 1"):
        fee_replay._validate_class(
            {
                "name": "A",
                "management_fee_rate": 0,
                "performance_fee_rate": 1.0,
                "hurdle_rate": 0,
                "high_water_mark": True,
                "crystallisation_months": 12,
            },
            0,
        )
    with pytest.raises(ValueError, match="management_fee_rate must not be negative"):
        fee_replay._validate_class(
            {
                "name": "A",
                "management_fee_rate": -0.1,
                "performance_fee_rate": 0.1,
                "hurdle_rate": 0,
                "high_water_mark": True,
                "crystallisation_months": 12,
            },
            0,
        )
    too_many = tmp_path / "terms.json"
    too_many.write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "A",
                        "management_fee_rate": 0,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    },
                    {
                        "name": "B",
                        "management_fee_rate": 0,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    },
                    {
                        "name": "C",
                        "management_fee_rate": 0,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="at most two classes"):
        fee_replay.load_terms(too_many)


def test_fee_replay_rejects_duplicate_class_names(tmp_path: Path) -> None:
    path = tmp_path / "terms.json"
    path.write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "Alpha",
                        "management_fee_rate": 0,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    },
                    {
                        "name": "alpha",
                        "management_fee_rate": 0,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(InputError, match="class 'alpha' name is duplicated"):
        fee_replay.load_terms(path)


def test_fee_replay_rejects_non_finite_terms(tmp_path: Path) -> None:
    path = tmp_path / "terms.json"
    path.write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "A",
                        "management_fee_rate": float("nan"),
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    }
                ]
            },
            allow_nan=True,
        ),
        encoding="utf-8",
    )
    with pytest.raises(InputError, match="management_fee_rate must be a finite number"):
        fee_replay.load_terms(path)


@pytest.mark.parametrize("management_fee_rate", [0.01, 0.0])
def test_fee_replay_not_computed_division_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], management_fee_rate: float
) -> None:
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "returns.csv").write_text(
        "month,gross_return\n2024-01,-1.0\n2024-02,0.01\n",
        encoding="utf-8",
    )
    (fund / "terms.json").write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "A",
                        "management_fee_rate": management_fee_rate,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = fee_replay.run(Namespace(fund_dir=fund, out=out))
    assert code == 2
    captured = capsys.readouterr().out
    assert "not computed:" in captured
    assert "'2024-01'" in captured
    assert "'A'" in captured
    assert not (out / "fee-replay.json").exists()
    assert not (out / "fee-replay.xlsx").exists()


def test_fee_replay_not_computed_non_positive_net_nav(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fund = tmp_path / "fund"
    fund.mkdir()
    returns = "month,gross_return\n2024-01,-1.0\n2024-02,0.0\n2024-03,0.0\n"
    (fund / "returns.csv").write_text(returns, encoding="utf-8")
    (fund / "terms.json").write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "A",
                        "management_fee_rate": 0.05,
                        "performance_fee_rate": 0.2,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 1,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = fee_replay.run(Namespace(fund_dir=fund, out=out))
    assert code == 2
    captured = capsys.readouterr().out
    assert "not computed:" in captured
    assert "2024-01" in captured
    assert not out.exists() or not (out / "fee-replay.json").exists()


def test_fee_replay_not_computed_missing_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "returns.csv").write_text(
        "month,gross_return\n2024-01,0.01\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = fee_replay.run(Namespace(fund_dir=fund, out=out))
    assert code == 2
    assert "not computed:" in capsys.readouterr().out
    assert not (out / "fee-replay.xlsx").exists()

    fund_b = tmp_path / "fund_b"
    fund_b.mkdir()
    (fund_b / "terms.json").write_text(
        json.dumps(
            {
                "classes": [
                    {
                        "name": "A",
                        "management_fee_rate": 0,
                        "performance_fee_rate": 0.1,
                        "hurdle_rate": 0,
                        "high_water_mark": True,
                        "crystallisation_months": 12,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out_b = tmp_path / "out_b"
    code = fee_replay.run(Namespace(fund_dir=fund_b, out=out_b))
    assert code == 2
    assert "not computed:" in capsys.readouterr().out
    assert not (out_b / "fee-replay.xlsx").exists()


def _write_single_class_fund(fund: Path, returns: str, **overrides: object) -> None:
    fund.mkdir()
    (fund / "returns.csv").write_text(returns, encoding="utf-8")
    terms = {
        "name": "A",
        "management_fee_rate": 0.0,
        "performance_fee_rate": 0.2,
        "hurdle_rate": 0,
        "high_water_mark": True,
        "crystallisation_months": 12,
    }
    terms.update(overrides)
    (fund / "terms.json").write_text(json.dumps({"classes": [terms]}), encoding="utf-8")


@pytest.mark.parametrize(
    ("returns", "overrides", "month"),
    [
        ("month,gross_return\n2024-01,-1.0\n2024-02,0.01\n", {}, "2024-01"),
        ("month,gross_return\n2024-01,0.01\n2024-02,-1.5\n", {}, "2024-02"),
        (
            "month,gross_return\n2024-01,1.0\n2024-02,0.0\n",
            {"management_fee_rate": 18.0},
            "2024-02",
        ),
    ],
)
def test_fee_replay_not_computed_non_positive_month(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    returns: str,
    overrides: dict[str, object],
    month: str,
) -> None:
    fund = tmp_path / "fund"
    _write_single_class_fund(fund, returns, **overrides)
    out = tmp_path / "out"
    assert fee_replay.run(Namespace(fund_dir=fund, out=out)) == 2
    captured = capsys.readouterr().out
    assert captured.startswith("not computed:")
    assert f"'{month}'" in captured
    assert "'A'" in captured
    assert not out.exists() or not any(out.iterdir())


@pytest.mark.parametrize("name", ["summary", "Summary", "SUMMARY"])
def test_fee_replay_rejects_summary_class_name(tmp_path: Path, name: str) -> None:
    path = tmp_path / "terms.json"
    path.write_text(
        json.dumps({"classes": [_default_terms(name=name, crystallisation_months=12)]}),
        encoding="utf-8",
    )
    with pytest.raises(InputError, match="reserved for the summary sheet"):
        fee_replay.load_terms(path)
