"""Tests for the monitoring-rule calibrator diagnostic."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

import formulas
import numpy as np
import openpyxl
import pytest

from manager_diagnostics import cli
from manager_diagnostics.tools import rule_calibrator
from manager_diagnostics.tools.rule_calibrator import (
    censored_quantile,
    check_probability,
    count_alarms,
    first_firing,
    simulate,
    trailing_mean_flags,
    variance_factor,
)
from tests.workbook_rules import array_formulas

DATA_DIR = Path(__file__).resolve().parent / "data" / "rule_calibrator"
INDEPENDENT_DIR = DATA_DIR / "independent"
AUTOCORRELATED_DIR = DATA_DIR / "autocorrelated"
TOL = 1e-6


def _extract_scalar(cell: Any) -> float:
    raw = cell.value if hasattr(cell, "value") else cell
    while isinstance(raw, np.ndarray):
        raw = raw.item() if raw.size == 1 else raw.flat[0]
    return float(raw)


def _base_config() -> dict[str, Any]:
    return json.loads((INDEPENDENT_DIR / "rules.json").read_text(encoding="utf-8"))


def test_rule_calibrator_check_probability() -> None:
    rules = ((36, 0.0), (12, -0.03), (60, 0.01))
    active_returns = (0.03, 0.0, -0.03)
    tracking_error = 0.06

    expected_zero = (
        (0.193238, 0.5, 0.806762),
        (0.158655, 0.308538, 0.5),
        (0.228028, 0.645306, 0.931981),
    )
    for (window, threshold), expected_row in zip(rules, expected_zero, strict=True):
        assert variance_factor(window, 0.0) == pytest.approx(1.0, abs=TOL)
        for active_return, expected_prob in zip(active_returns, expected_row, strict=True):
            actual = check_probability(active_return, tracking_error, 0.0, window, threshold)
            assert actual == pytest.approx(expected_prob, abs=TOL)

    expected_vf_02 = (1.482639, 1.447917, 1.489583)
    expected_prob_02 = (
        (0.238469, 0.5, 0.761531),
        (0.202972, 0.338878, 0.5),
        (0.270698, 0.619951, 0.889035),
    )
    for (window, threshold), expected_vf, expected_row in zip(
        rules, expected_vf_02, expected_prob_02, strict=True
    ):
        assert variance_factor(window, 0.2) == pytest.approx(expected_vf, abs=TOL)
        for active_return, expected_prob in zip(active_returns, expected_row, strict=True):
            actual = check_probability(active_return, tracking_error, 0.2, window, threshold)
            assert actual == pytest.approx(expected_prob, abs=TOL)


def test_rule_calibrator_conventions() -> None:
    series = [0.02, 0.01, -0.01, -0.03, 0.01, 0.04, -0.02, -0.03, -0.01, 0.05, 0.02]
    flags = trailing_mean_flags(series, 3, 0.0)
    assert flags == [False, True, True, False, False, True, True, False, False]
    assert count_alarms(flags) == 2
    assert first_firing(flags) == 1

    started_fired = [True, True, False, True, False, False]
    assert count_alarms(started_fired) == 1
    assert first_firing(started_fired) == 1

    never_fired = [False, False, False, False]
    assert count_alarms(never_fired) == 0
    assert first_firing(never_fired) is None

    censored = [3, 5, None, 7, None, 2, 9, None, None, None]
    assert censored_quantile(censored, 0.5) == 9
    assert censored_quantile(censored, 0.9) is None

    uncensored = [4, 1, 6, 2]
    assert censored_quantile(uncensored, 0.5) == 2
    assert censored_quantile(uncensored, 0.9) == 6
    assert censored_quantile([], 0.5) is None


def test_rule_calibrator_simulation_matches_closed_form(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    code = cli.main(["rule-calibrator", "--fund-dir", str(INDEPENDENT_DIR), "--out", str(out_dir)])
    assert code == 0

    payload = json.loads((out_dir / "rule-calibrator.json").read_text(encoding="utf-8"))
    by_key = {(row["rule"], row["scenario"]): row for row in payload["results"]}

    rules = ("36m below zero", "12m below -3pct", "60m below 1pct")
    for rule_name in rules:
        exp_row = by_key[(rule_name, "expected")]
        assert abs(exp_row["already_fired_share"] - exp_row["check_probability"]) <= 0.015

        skill_gone = by_key[(rule_name, "skill gone")]
        negative = by_key[(rule_name, "negative")]
        assert negative["median_months_to_fire"] is not None
        assert skill_gone["median_months_to_fire"] is not None
        assert negative["median_months_to_fire"] <= skill_gone["median_months_to_fire"]

    r36_exp = by_key[("36m below zero", "expected")]
    assert 2.95 <= r36_exp["alarms_per_ten_years"] <= 3.25
    assert 0.83 <= r36_exp["fires_within_horizon"] <= 0.875
    assert 40 <= r36_exp["median_months_to_fire"] <= 45
    assert r36_exp["p90_months_to_fire"] is None

    r36_gone = by_key[("36m below zero", "skill gone")]
    assert 22 <= r36_gone["median_months_to_fire"] <= 25
    assert 61 <= r36_gone["p90_months_to_fire"] <= 67

    r36_neg = by_key[("36m below zero", "negative")]
    assert 15 <= r36_neg["median_months_to_fire"] <= 18
    assert 34 <= r36_neg["p90_months_to_fire"] <= 39


def test_rule_calibrator_workbook_agrees_with_python(tmp_path: Path) -> None:
    for name, folder in (("independent", INDEPENDENT_DIR), ("autocorrelated", AUTOCORRELATED_DIR)):
        out_dir = tmp_path / name
        code = cli.main(["rule-calibrator", "--fund-dir", str(folder), "--out", str(out_dir)])
        assert code == 0

        xlsx_path = out_dir / "rule-calibrator.xlsx"
        json_path = out_dir / "rule-calibrator.json"
        assert xlsx_path.exists()
        assert json_path.exists()

        payload = json.loads(json_path.read_text(encoding="utf-8"))
        book = openpyxl.load_workbook(xlsx_path, data_only=False)
        assert book.sheetnames == ["inputs", "summary", "simulation"]
        assert book.vba_archive is None

        ws_summary = book["summary"]
        ws_sim = book["simulation"]
        assert ws_sim["A1"].value == "Python calculation: not a formula"
        # Seed is written as a string to preserve exact integer value (issue #18)
        assert ws_sim["B2"].value == str(payload["seed"])
        assert int(ws_sim["B2"].value) == payload["seed"]
        assert ws_sim["B3"].value == payload["paths"]
        assert ws_sim["B4"].value == payload["horizon_months"]

        model = formulas.ExcelModel().loads(str(xlsx_path)).finish()
        solution = model.calculate()
        prefix = f"'[{xlsx_path.name}]SUMMARY'!"

        for idx, record in enumerate(payload["results"], start=2):
            prob_raw = ws_summary.cell(row=idx, column=9).value
            fired_raw = ws_summary.cell(row=idx, column=10).value
            assert isinstance(prob_raw, str) and prob_raw.startswith("=")
            assert isinstance(fired_raw, str) and fired_raw.startswith("=")

            excel_prob = _extract_scalar(solution[f"{prefix}I{idx}"])
            excel_fired = _extract_scalar(solution[f"{prefix}J{idx}"])
            assert excel_prob == pytest.approx(record["check_probability"], abs=TOL)
            assert excel_fired == pytest.approx(record["fired_months_per_ten_years"], abs=TOL)

            sim_row = 5 + idx
            expected_p90 = (
                f"more than {payload['horizon_months']} months"
                if record["p90_months_to_fire"] is None
                else record["p90_months_to_fire"]
            )
            assert ws_sim.cell(row=sim_row, column=9).value == expected_p90


def test_rule_calibrator_two_month_workbook_agrees_with_python(tmp_path: Path) -> None:
    rho = 1 - 2**-27
    config = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06, "autocorrelation": rho},
        "rules": [
            {"name": "2m below zero", "statistic": "mean", "window_months": 2, "threshold": 0.0}
        ],
        "horizon_months": 12,
        "paths": 1000,
        "seed": 7,
    }
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(config), encoding="utf-8")
    out_dir = tmp_path / "out"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)]) == 0

    xlsx_path = out_dir / "rule-calibrator.xlsx"
    model = formulas.ExcelModel().loads(str(xlsx_path)).finish()
    solution = model.calculate()
    prefix = f"'[{xlsx_path.name}]SUMMARY'!"
    expected_vf = variance_factor(2, rho)
    expected_prob = check_probability(0.03, 0.06, rho, 2, 0.0)
    assert expected_vf == 1 + rho
    assert _extract_scalar(solution[f"{prefix}G2"]) == pytest.approx(expected_vf, abs=TOL)
    assert _extract_scalar(solution[f"{prefix}I2"]) == pytest.approx(expected_prob, abs=TOL)
    assert _extract_scalar(solution[f"{prefix}J2"]) == pytest.approx(120 * expected_prob, abs=TOL)


def test_rule_calibrator_three_month_workbook_agrees_with_python(tmp_path: Path) -> None:
    rho = 1 - 2**-27
    config = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06, "autocorrelation": rho},
        "rules": [
            {"name": "3m below zero", "statistic": "mean", "window_months": 3, "threshold": 0.0}
        ],
        "horizon_months": 12,
        "paths": 1000,
        "seed": 7,
    }
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(config), encoding="utf-8")
    out_dir = tmp_path / "out"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)]) == 0

    xlsx_path = out_dir / "rule-calibrator.xlsx"
    model = formulas.ExcelModel().loads(str(xlsx_path)).finish()
    solution = model.calculate()
    prefix = f"'[{xlsx_path.name}]SUMMARY'!"
    expected_vf = variance_factor(3, rho)
    expected_prob = check_probability(0.03, 0.06, rho, 3, 0.0)
    assert _extract_scalar(solution[f"{prefix}G2"]) == pytest.approx(expected_vf, abs=TOL)
    assert _extract_scalar(solution[f"{prefix}I2"]) == pytest.approx(expected_prob, abs=TOL)
    assert _extract_scalar(solution[f"{prefix}J2"]) == pytest.approx(120 * expected_prob, abs=TOL)


@pytest.mark.parametrize("rho", [-0.5, 0.0, 1 - 2**-27])
def test_rule_calibrator_one_month_variance_factor_is_one(rho: float) -> None:
    assert variance_factor(1, rho) == 1.0


def test_rule_calibrator_workbook_needs_no_array_formulas(tmp_path: Path) -> None:
    for name, folder in (("independent", INDEPENDENT_DIR), ("autocorrelated", AUTOCORRELATED_DIR)):
        out_dir = tmp_path / name
        code = cli.main(["rule-calibrator", "--fund-dir", str(folder), "--out", str(out_dir)])
        assert code == 0
        assert array_formulas(out_dir / "rule-calibrator.xlsx") == []


def test_rule_calibrator_is_reproducible(tmp_path: Path) -> None:
    cfg = _base_config()
    cfg["paths"] = 2000

    fund_a = tmp_path / "fund_a"
    fund_a.mkdir()
    (fund_a / "rules.json").write_text(json.dumps(cfg), encoding="utf-8")

    out_1 = tmp_path / "out_1"
    out_2 = tmp_path / "out_2"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund_a), "--out", str(out_1)]) == 0
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund_a), "--out", str(out_2)]) == 0

    text_1 = (out_1 / "rule-calibrator.json").read_text(encoding="utf-8")
    text_2 = (out_2 / "rule-calibrator.json").read_text(encoding="utf-8")
    assert text_1 == text_2

    cfg_other = copy.deepcopy(cfg)
    cfg_other["seed"] = cfg["seed"] + 1
    fund_b = tmp_path / "fund_b"
    fund_b.mkdir()
    (fund_b / "rules.json").write_text(json.dumps(cfg_other), encoding="utf-8")
    out_3 = tmp_path / "out_3"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund_b), "--out", str(out_3)]) == 0

    data_1 = json.loads(text_1)
    data_3 = json.loads((out_3 / "rule-calibrator.json").read_text(encoding="utf-8"))
    for row_1, row_3 in zip(data_1["results"], data_3["results"], strict=True):
        assert row_1["check_probability"] == row_3["check_probability"]
        assert row_1["fired_months_per_ten_years"] == row_3["fired_months_per_ten_years"]

    sim_changed = any(
        row_1["alarms_per_ten_years"] != row_3["alarms_per_ten_years"]
        or row_1["already_fired_share"] != row_3["already_fired_share"]
        for row_1, row_3 in zip(data_1["results"], data_3["results"], strict=True)
    )
    assert sim_changed


def test_rule_calibrator_names_rules_it_cannot_evaluate(tmp_path: Path) -> None:
    cfg = _base_config()
    cfg["paths"] = 1500
    cfg["rules"].append(
        {"name": "36m ir below half", "statistic": "ir", "window_months": 36, "threshold": 0.5}
    )

    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(cfg), encoding="utf-8")
    out_dir = tmp_path / "out"

    code = cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)])
    assert code == 0

    payload = json.loads((out_dir / "rule-calibrator.json").read_text(encoding="utf-8"))
    assert len(payload["not_evaluated"]) == 1
    assert payload["not_evaluated"][0]["rule"] == "36m ir below half"
    assert "ir" in payload["not_evaluated"][0]["reason"]
    assert len(payload["results"]) == 9

    book = openpyxl.load_workbook(out_dir / "rule-calibrator.xlsx", data_only=False)
    ws_summary = book["summary"]
    found_note = [
        (ws_summary.cell(row=r, column=1).value, ws_summary.cell(row=r, column=2).value)
        for r in range(2, ws_summary.max_row + 1)
        if ws_summary.cell(row=r, column=1).value == "36m ir below half"
    ]
    assert len(found_note) == 1
    assert str(found_note[0][1]).startswith("not evaluated:")


def test_rule_calibrator_not_computed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing_dir = tmp_path / "missing"
    missing_dir.mkdir()
    out_missing = tmp_path / "out_missing"
    code = cli.main(["rule-calibrator", "--fund-dir", str(missing_dir), "--out", str(out_missing)])
    assert code == 2
    assert "not computed:" in capsys.readouterr().out
    assert not out_missing.exists()

    # When all rules have unsupported statistics, exit code 2, no output files
    cfg = _base_config()
    cfg["rules"] = [{"name": "only ir", "statistic": "ir", "window_months": 36, "threshold": 0.5}]
    unsup_dir = tmp_path / "unsupported"
    unsup_dir.mkdir()
    (unsup_dir / "rules.json").write_text(json.dumps(cfg), encoding="utf-8")
    out_unsup = tmp_path / "out_unsup"
    code_unsup = cli.main(
        ["rule-calibrator", "--fund-dir", str(unsup_dir), "--out", str(out_unsup)]
    )
    assert code_unsup == 2
    assert "not computed:" in capsys.readouterr().out
    assert not out_unsup.exists()


def test_cli_list_includes_rule_calibrator(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.strip().startswith("rule-calibrator:") for line in lines)


@pytest.mark.parametrize(
    ("mutator", "expected_field"),
    [
        (lambda c: c["expected"].__setitem__("tracking_error", 0.0), "tracking_error"),
        (lambda c: c["expected"].__setitem__("tracking_error", -0.05), "tracking_error"),
        (lambda c: c["expected"].__setitem__("autocorrelation", 1.0), "autocorrelation"),
        (lambda c: c["expected"].__setitem__("autocorrelation", -1.0), "autocorrelation"),
        (lambda c: c["expected"].__setitem__("active_return", float("nan")), "active_return"),
        (lambda c: c["expected"].__setitem__("active_return", float("inf")), "active_return"),
        (lambda c: c["rules"][0].__setitem__("window_months", 1), "window_months"),
        (lambda c: c["rules"][0].__setitem__("window_months", 12.5), "window_months"),
        (lambda c: c.__setitem__("horizon_months", 11), "horizon_months"),
        (lambda c: c.__setitem__("horizon_months", 12.5), "horizon_months"),
        (lambda c: c.__setitem__("paths", 999), "paths"),
        (lambda c: c.__setitem__("paths", True), "paths"),
        (lambda c: c.__setitem__("rules", []), "rules"),
        (
            lambda c: c.__setitem__(
                "rules",
                [
                    {
                        "name": f"rule {i}",
                        "statistic": "mean",
                        "window_months": 12,
                        "threshold": 0.0,
                    }
                    for i in range(21)
                ],
            ),
            "rules",
        ),
        (
            lambda c: c.__setitem__(
                "changed",
                [{"name": f"scen {i}", "active_return": 0.0} for i in range(6)],
            ),
            "changed",
        ),
        (lambda c: c["rules"][0].__setitem__("name", ""), "name"),
        (lambda c: c["rules"][0].__setitem__("name", "expected"), "name"),
        (lambda c: c["rules"][0].__setitem__("name", "bad/name"), "name"),
        (
            lambda c: c["rules"][1].__setitem__("name", c["rules"][0]["name"].upper()),
            "name",
        ),
        (lambda c: c["changed"][0].__setitem__("name", "Expected"), "name"),
        (lambda c: c["changed"][0].__setitem__("name", "bad:scen"), "name"),
        (
            lambda c: c["changed"][1].__setitem__("name", c["changed"][0]["name"].upper()),
            "name",
        ),
    ],
)
def test_rule_calibrator_validation_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mutator: Any,
    expected_field: str,
) -> None:
    cfg = _base_config()
    mutator(cfg)
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(cfg, allow_nan=True), encoding="utf-8")
    out_dir = tmp_path / "out"

    code = cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)])
    output = capsys.readouterr().out
    assert code == 2
    assert "not computed:" in output
    assert expected_field in output
    assert not out_dir.exists()


def test_rule_calibrator_defaults_and_edge_cases(tmp_path: Path) -> None:
    cfg = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06},
        "rules": [
            {"name": "12m below zero", "statistic": "mean", "window_months": 12, "threshold": 0.0}
        ],
        "horizon_months": 24,
        "paths": 1000,
        "seed": 7,
    }
    payload = simulate(cfg)
    assert payload["expected"]["autocorrelation"] == 0.0
    assert len(payload["results"]) == 1
    assert payload["results"][0]["scenario"] == "expected"

    # Extreme threshold so all paths start fired at month 0 (paths_from_clear == 0).
    extreme = copy.deepcopy(cfg)
    extreme["rules"][0]["threshold"] = 100.0
    fund = tmp_path / "extreme"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(extreme), encoding="utf-8")
    out_dir = tmp_path / "out_extreme"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)]) == 0
    ext_payload = json.loads((out_dir / "rule-calibrator.json").read_text(encoding="utf-8"))
    rec = ext_payload["results"][0]
    assert rec["paths_from_clear"] == 0
    assert rec["fires_within_horizon"] is None
    assert rec["censored_share"] is None
    assert rec["median_months_to_fire"] is None
    assert rec["p90_months_to_fire"] is None

    # Verify pure-function error guards.
    with pytest.raises(ValueError, match="window"):
        variance_factor(0, 0.0)
    with pytest.raises(ValueError, match="rho"):
        variance_factor(12, 1.0)
    with pytest.raises(ValueError, match="tracking_error"):
        check_probability(0.03, 0.0, 0.0, 12, 0.0)
    with pytest.raises(ValueError, match="window"):
        trailing_mean_flags([0.01, 0.02], 0, 0.0)
    with pytest.raises(ValueError, match="active length"):
        trailing_mean_flags([0.01, 0.02], 5, 0.0)
    with pytest.raises(ValueError, match="q must be"):
        censored_quantile([1, 2], 0.0)


def test_rule_calibrator_vectorised_matches_pure_functions() -> None:
    """Confirm the vectorised AR(1) engine matches the scalar pure functions path by path."""
    cfg = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06, "autocorrelation": 0.2},
        "changed": [{"name": "drop", "active_return": 0.0}],
        "rules": [
            {"name": "6m below zero", "statistic": "mean", "window_months": 6, "threshold": 0.0}
        ],
        "horizon_months": 12,
        "paths": 1000,
        "seed": 42,
    }
    payload = simulate(cfg)
    deviations = rule_calibrator._simulate_deviations(
        paths=1000,
        total_months=18,
        monthly_std=0.06 / np.sqrt(12.0),
        rho=0.2,
        seed=42,
    )
    mean_path = np.array([0.03 / 12.0] * 6 + [0.0] * 12)
    active = deviations + mean_path[None, :]

    alarms = []
    clear_firsts: list[int | None] = []
    already_fired = 0
    for row in active:
        flags = trailing_mean_flags(row.tolist(), 6, 0.0)
        alarms.append(count_alarms(flags))
        if flags[0]:
            already_fired += 1
        else:
            clear_firsts.append(first_firing(flags))

    rec = payload["results"][1]  # "drop" scenario
    assert rec["already_fired_share"] == pytest.approx(already_fired / 1000, abs=1e-12)
    assert rec["alarms_per_ten_years"] == pytest.approx(float(np.mean(alarms)) * 10.0, abs=1e-12)
    assert rec["paths_from_clear"] == len(clear_firsts)
    assert rec["median_months_to_fire"] == censored_quantile(clear_firsts, 0.5)
    assert rec["p90_months_to_fire"] == censored_quantile(clear_firsts, 0.9)


def test_rule_calibrator_no_clear_paths_is_not_computed(tmp_path: Path) -> None:
    """A rule fired on every path at month 0 has no time to fire; the workbook must say so."""

    fund = tmp_path / "fund"
    fund.mkdir()
    config = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06},
        "changed": [{"name": "gone", "active_return": 0.0}],
        "rules": [
            {"name": "always fired", "statistic": "mean", "window_months": 36, "threshold": 0.5},
            {"name": "never fires", "statistic": "mean", "window_months": 12, "threshold": -0.9},
        ],
        "horizon_months": 24,
        "paths": 1000,
        "seed": 1,
    }
    (fund / "rules.json").write_text(json.dumps(config), encoding="utf-8")
    out = tmp_path / "out"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out)]) == 0

    sheet = openpyxl.load_workbook(out / "rule-calibrator.xlsx")["simulation"]
    rows = {(row[0], row[1]): row for row in sheet.iter_rows(min_row=7, values_only=True)}
    for scenario in ("expected", "gone"):
        fired = rows[("always fired", scenario)]
        assert fired[4] == 0
        assert fired[7] == "not computed: no clear paths"
        assert fired[8] == "not computed: no clear paths"
        clear = rows[("never fires", scenario)]
        assert clear[4] == 1000
        assert clear[7] == "more than 24 months"
        assert clear[8] == "more than 24 months"


def _example_config() -> dict[str, Any]:
    return json.loads((INDEPENDENT_DIR / "rules.json").read_text(encoding="utf-8"))


def test_rule_calibrator_keeps_a_64_bit_seed_exact() -> None:
    config = _example_config()
    config["seed"] = 9007199254740993
    config["paths"] = 1000
    assert rule_calibrator.validate_config(config)["seed"] == 9007199254740993
    assert rule_calibrator.simulate(config)["seed"] == 9007199254740993


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("seed", -1),
        ("seed", True),
        ("seed", 1.5),
        ("paths", True),
        ("horizon_months", 12.5),
    ],
)
def test_rule_calibrator_rejects_values_that_are_not_whole_numbers(field: str, value: Any) -> None:
    config = _example_config()
    config[field] = value
    with pytest.raises(rule_calibrator.ConfigError, match=field):
        rule_calibrator.validate_config(config)


@pytest.mark.parametrize(
    "statistic",
    [
        "=1+1",  # contains formula
        "",  # empty
        "x" * 41,  # too long (>40 chars)
        7,  # not a string
        "a\tb",  # contains tab
    ],
)
def test_rule_calibrator_rejects_a_statistic_that_is_not_a_plain_label(statistic: Any) -> None:
    config = _example_config()
    config["rules"][0]["statistic"] = statistic
    with pytest.raises(rule_calibrator.ConfigError, match="statistic"):
        rule_calibrator.validate_config(config)


def test_rule_calibrator_accepts_statistic_with_spaces() -> None:
    """Issue #18: statistics with spaces (like 'information ratio') should be accepted."""
    config = _example_config()
    config["rules"][0]["statistic"] = "information ratio"
    # Should not raise an error
    result = rule_calibrator.validate_config(config)
    assert result["rules"][0]["statistic"] == "information ratio"


@pytest.mark.parametrize(
    "content",
    [b"{not json", json.dumps({"expected": {}}).encode("utf-16")],
)
def test_rule_calibrator_unreadable_rules_file_is_not_computed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_bytes(content)
    out = tmp_path / "out"
    assert cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out)]) == 2
    assert capsys.readouterr().out.startswith("not computed:")
    assert not out.exists()


def test_rule_calibrator_variance_factor_cancellation_fix() -> None:
    """Issue #18: variance_factor(2, 1 - 2**-27) must return 1 + rho, not 1.0."""
    rho = 1.0 - 2.0**-27
    expected = 1.0 + rho
    actual = variance_factor(2, rho)
    assert actual == pytest.approx(expected, rel=1e-15), f"Expected {expected}, got {actual}"


def _reference_check_probability_direct_ar1(
    active_return: float,
    tracking_error: float,
    rho: float,
    window: int,
    threshold: float,
) -> float:
    """Steady-state firing probability using a direct AR(1) variance-factor sum (reference only)."""
    if rho == 0.0 or window == 1:
        vf = 1.0
    else:
        total = 0.0
        rho_power = rho
        for k in range(1, window):
            total += float(window - k) * rho_power
            rho_power *= rho
        vf = 1.0 + 2.0 * total / float(window)
    mu = active_return / 12.0
    sigma = tracking_error / math.sqrt(12.0)
    z = (threshold / 12.0 - mu) / (sigma * math.sqrt(vf / window))
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def test_36_month_firing_probability() -> None:
    """Issue #36: 36-month below-zero rule must not collapse vf when rho is close to 1."""
    window = 36
    rho = 1.0 - 2.0**-40
    active_return = 0.03
    tracking_error = 0.06
    threshold = 0.0

    reference = _reference_check_probability_direct_ar1(
        active_return, tracking_error, rho, window, threshold
    )
    assert round(reference * 100.0, 2) == 44.26

    actual = check_probability(active_return, tracking_error, rho, window, threshold)
    assert round(actual * 100.0, 2) == round(reference * 100.0, 2)


def test_rule_calibrator_handles_mixed_statistic_labels_with_whitespace(
    tmp_path: Path,
) -> None:
    """Issue #18: CLI must process mixed rule file with 'information ratio' successfully."""
    # Create a config with both supported and unsupported statistics
    config = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06},
        "rules": [
            {"name": "36m mean", "statistic": "mean", "window_months": 36, "threshold": 0.0},
            {
                "name": "36m ir below half",
                "statistic": "information ratio",
                "window_months": 36,
                "threshold": 0.5,
            },
        ],
        "horizon_months": 120,
        "paths": 1000,
        "seed": 42,
    }
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(config), encoding="utf-8")
    out_dir = tmp_path / "out"

    # Should exit with code 0 and write both outputs
    code = cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)])
    assert code == 0, "CLI should exit with code 0 for mixed rule file"
    assert (out_dir / "rule-calibrator.xlsx").exists()
    assert (out_dir / "rule-calibrator.json").exists()

    # Check that the JSON reports the unsupported rule as not evaluated
    payload = json.loads((out_dir / "rule-calibrator.json").read_text(encoding="utf-8"))
    assert len(payload["not_evaluated"]) == 1
    assert payload["not_evaluated"][0]["rule"] == "36m ir below half"
    assert "information ratio" in payload["not_evaluated"][0]["reason"]
    # Should still have results for the supported rule
    assert len(payload["results"]) == 1  # Only the mean rule
    assert payload["results"][0]["rule"] == "36m mean"


def test_rule_calibrator_workbook_preserves_exact_seed(tmp_path: Path) -> None:
    """Issue #18: Workbook must preserve exact seed 9007199254740993."""
    large_seed = 9007199254740993
    config = {
        "expected": {"active_return": 0.03, "tracking_error": 0.06},
        "rules": [{"name": "test", "statistic": "mean", "window_months": 12, "threshold": 0.0}],
        "horizon_months": 24,
        "paths": 1000,
        "seed": large_seed,
    }
    fund = tmp_path / "fund"
    fund.mkdir()
    (fund / "rules.json").write_text(json.dumps(config), encoding="utf-8")
    out_dir = tmp_path / "out"

    code = cli.main(["rule-calibrator", "--fund-dir", str(fund), "--out", str(out_dir)])
    assert code == 0

    # Check JSON has the exact seed
    payload = json.loads((out_dir / "rule-calibrator.json").read_text(encoding="utf-8"))
    assert payload["seed"] == large_seed

    # Check workbook preserves the seed
    # The seed is written as a string in B2 to preserve exact value
    book = openpyxl.load_workbook(out_dir / "rule-calibrator.xlsx", data_only=True)
    ws_sim = book["simulation"]
    seed_cell = ws_sim["B2"].value
    # The cell value should be the string representation of the seed
    assert seed_cell == str(large_seed), f"Expected '{large_seed}', got {seed_cell!r}"
    # Convert back to int to verify it matches
    assert int(seed_cell) == large_seed


def test_rule_calibrator_variance_factor_extreme_negative_rho() -> None:
    """Regression: variance_factor(w, rho) > 0 and check_probability succeeds for extreme negative rho."""
    import math

    # Test extreme negative rho values
    extreme_rhos = [
        math.nextafter(-1.0, 0.0),  # Very close to -1 from above
        -1.0 + 2.0**-10,
        -1.0 + 2.0**-20,
        -1.0 + 2.0**-30,
        -1.0 + 2.0**-40,
        -1.0 + 2.0**-50,
    ]

    # Test various windows: odd and even, small and large
    windows = [2, 3, 4, 5, 10, 15, 20, 25, 30, 40, 50, 60, 1000]

    for rho in extreme_rhos:
        for window in windows:
            # variance_factor must be positive for all valid inputs
            vf = variance_factor(window, rho)
            assert vf > 0.0, f"variance_factor({window}, {rho}) = {vf} must be positive"

            # check_probability must not raise ValueError or ZeroDivisionError
            try:
                prob = check_probability(0.03, 0.06, rho, window, 0.0)
                assert 0.0 <= prob <= 1.0, f"check_probability returned {prob}, expected [0, 1]"
            except (ValueError, ZeroDivisionError) as exc:
                pytest.fail(
                    f"check_probability({0.03}, {0.06}, {rho}, {window}, {0.0}) raised {exc}"
                )
