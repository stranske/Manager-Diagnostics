"""Tests for the alpha check diagnostic."""

from __future__ import annotations

import json
import shutil
from argparse import Namespace
from decimal import Decimal
from pathlib import Path
from typing import Any

import formulas
import numpy as np
import openpyxl
import pytest

from manager_diagnostics import cli
from manager_diagnostics.inputs import read_monthly_csv
from manager_diagnostics.tools import alpha_check
from manager_diagnostics.tools.alpha_check import (
    _lagged_columns,
    _plain_columns,
    _prepare_inputs,
    default_hac_lags,
    regress,
)
from tests.workbook_rules import array_formulas

DATA_DIR = Path(__file__).resolve().parent / "data" / "alpha_check"
REL = 1e-6
STATS = ("coefficient", "classical_se", "newey_west_se", "se", "t", "p_value")


def approx(expected: float) -> Any:
    return pytest.approx(expected, rel=REL)


def _scalar(cell: Any) -> float:
    raw = cell.value if hasattr(cell, "value") else cell
    while isinstance(raw, np.ndarray):
        raw = raw.item() if raw.size == 1 else raw.flat[0]
    return float(raw)


def _copy_example(dst: Path) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DATA_DIR / "returns.csv", dst / "returns.csv")
    shutil.copy2(DATA_DIR / "factors.csv", dst / "factors.csv")
    return dst


def _run(fund_dir: Path, out_dir: Path, *extra: str) -> int:
    return cli.main(["alpha-check", "--fund-dir", str(fund_dir), "--out", str(out_dir), *extra])


def _payload(out_dir: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((out_dir / "alpha-check.json").read_text(encoding="utf-8"))
    return data


def _summary_rows(ws: Any) -> dict[str, int]:
    return {
        str(ws.cell(row, 1).value): row
        for row in range(2, ws.max_row + 1)
        if ws.cell(row, 1).value is not None
    }


def _assert_entry(entry: dict[str, Any], expected: tuple[float, ...]) -> None:
    for stat, value in zip(STATS, expected, strict=True):
        assert entry[stat] == approx(value), stat


def test_alpha_check_regression_vectors() -> None:
    y = [0.012, 0.004, -0.006, 0.009, 0.015, -0.011, -0.003, 0.008, 0.010, -0.002, 0.006, 0.001]
    x = [0.020, 0.010, -0.030, 0.015, 0.025, -0.040, 0.005, 0.010, 0.030, -0.010, 0.000, 0.012]
    columns = [[1.0] * 12, x]

    fit = regress(y, columns, 1)
    assert fit.coefficients == approx([0.00228284841, 0.3320387038])
    assert fit.classical_se == approx([0.001095531659, 0.05304237857])
    assert fit.ssr == approx(0.0001388435806)
    assert fit.r_squared == approx(0.796690303)
    assert fit.newey_west_se == approx([0.0008413002297, 0.0315287553])

    fit0 = regress(y, columns, 0)
    assert fit0.newey_west_se == approx([0.001015378482, 0.03195428494])
    assert fit0.coefficients == approx(list(fit.coefficients))

    assert [default_hac_lags(n) for n in (36, 60, 100, 120)] == [3, 3, 4, 4]


def test_alpha_check_regress_guards() -> None:
    with pytest.raises(ValueError, match="hac_lags"):
        regress([0.01, 0.02, 0.03], [[1.0, 1.0, 1.0]], -1)
    with pytest.raises(ValueError, match="linearly dependent"):
        regress(
            [0.01, 0.02, 0.04, 0.03], [[1.0] * 4, [0.1, 0.2, 0.3, 0.5], [0.2, 0.4, 0.6, 1.0]], 0
        )
    with pytest.raises(ValueError, match="observations"):
        regress([0.01, 0.02], [[1.0, 1.0], [0.1, 0.2]], 0)
    with pytest.raises(ValueError, match="n must be"):
        default_hac_lags(0)


def test_alpha_check_worked_example(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    assert _run(DATA_DIR, out_dir) == 0
    payload = _payload(out_dir)

    assert payload["window"] == {"first_month": "2021-01", "last_month": "2025-12", "months": 60}
    assert payload["factors"] == ["Equity", "Credit"]
    assert payload["lags"] == 2
    assert payload["hac_lags"] == 3
    assert payload["market"] == "Equity"
    assert payload["significance"] == approx(0.05)

    plain, lagged, down = payload["plain"], payload["lagged"], payload["down_market"]
    assert (plain["observations"], plain["parameters"]) == (60, 3)
    assert (lagged["observations"], lagged["parameters"]) == (60, 7)
    _assert_entry(
        plain["alpha"],
        (0.0047344831, 0.0015767289, 0.002250082, 0.002250082, 2.1041381, 0.039788926),
    )
    assert [b["name"] for b in plain["betas"]] == ["Equity", "Credit"]
    _assert_entry(
        plain["betas"][0],
        (0.36662969, 0.037038925, 0.046583682, 0.046583682, 7.870346, 1.1287015e-10),
    )
    _assert_entry(
        plain["betas"][1],
        (0.27458814, 0.11929189, 0.092051027, 0.11929189, 2.3018173, 0.025020528),
    )
    _assert_entry(
        lagged["alpha"],
        (0.0023844622, 0.0012754207, 0.0016363226, 0.0016363226, 1.4572079, 0.15095877),
    )
    summed = {b["name"]: b for b in lagged["summed_betas"]}
    _assert_entry(
        summed["Equity"],
        (0.5775929, 0.036386198, 0.038230139, 0.038230139, 15.108313, 7.4676014e-21),
    )
    _assert_entry(
        summed["Credit"],
        (0.28994025, 0.15357135, 0.17698396, 0.17698396, 1.638229, 0.10729794),
    )
    lag_betas = {(b["name"], b["lag"]): b for b in lagged["lag_betas"]}
    assert sorted(lag_betas) == [("Credit", 1), ("Credit", 2), ("Equity", 1), ("Equity", 2)]
    _assert_entry(
        lag_betas[("Equity", 1)],
        (0.13286091, 0.025866239, 0.018552132, 0.025866239, 5.1364602, 4.1000508e-06),
    )
    _assert_entry(
        lag_betas[("Equity", 2)],
        (0.13152807, 0.026418596, 0.031351905, 0.031351905, 4.1952178, 0.00010427114),
    )
    _assert_entry(
        lag_betas[("Credit", 1)],
        (0.050194669, 0.083002701, 0.086181226, 0.086181226, 0.5824316, 0.56274573),
    )
    _assert_entry(
        lag_betas[("Credit", 2)],
        (-0.080927904, 0.081618584, 0.094176552, 0.094176552, -0.85932115, 0.39403351),
    )

    assert down["status"] == "computed"
    assert down["market"] == "Equity"
    assert (down["observations"], down["parameters"]) == (60, 4)
    _assert_entry(
        down["alpha"],
        (0.011388378, 0.0024553184, 0.0028722811, 0.0028722811, 3.9649246, 0.00021046287),
    )
    _assert_entry(
        down["betas"][0],
        (0.19596079, 0.061178432, 0.058382401, 0.061178432, 3.2031026, 0.002243926),
    )
    _assert_entry(
        down["betas"][1],
        (0.23452795, 0.11044064, 0.11301667, 0.11301667, 2.0751625, 0.042577312),
    )
    _assert_entry(
        down["difference"],
        (0.37414639, 0.11136589, 0.10018036, 0.11136589, 3.359614, 0.0014101489),
    )

    assert plain["r_squared"] == approx(0.69966036)
    assert lagged["r_squared"] == approx(0.87026214)
    assert down["r_squared"] == approx(0.7500406)
    lag_test = payload["lag_test"]
    assert lag_test["f"] == approx(17.423391)
    assert (lag_test["df1"], lag_test["df2"]) == (4, 53)
    assert lag_test["p_value"] == approx(3.5081939e-09)
    assert lag_test["flag"] is True
    assert payload["alpha_change"] == approx(0.0023500209)
    assert plain["alpha"]["annualised"] == approx(0.056813797)
    assert lagged["alpha"]["annualised"] == approx(12 * 0.0023844622)
    assert down["up_beta"] == approx(0.19596079)
    assert down["down_beta"] == approx(0.57010719)
    assert down["flag"] is True
    assert down["difference_positive"] is True


def _recalculate(xlsx_path: Path) -> Any:
    return formulas.ExcelModel().loads(str(xlsx_path)).finish().calculate()


def test_alpha_check_other_settings(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    code = _run(
        DATA_DIR,
        out_dir,
        "--window",
        "48",
        "--lags",
        "1",
        "--hac-lags",
        "0",
        "--market",
        "Credit",
        "--significance",
        "0.1",
    )
    assert code == 0
    payload = _payload(out_dir)
    assert payload["window"] == {"first_month": "2022-01", "last_month": "2025-12", "months": 48}
    assert (payload["lags"], payload["hac_lags"], payload["market"]) == (1, 0, "Credit")

    expected = {
        "plain alpha coefficient": 0.0038801137,
        "plain alpha se": 0.0020024183,
        "plain alpha p_value": 0.058948814,
        "lagged alpha coefficient": 0.0019853644,
        "lagged alpha se": 0.001765309,
        "summed beta Equity coefficient": 0.50401029,
        "summed beta Equity classical_se": 0.047659636,
        "summed beta Equity newey_west_se": 0.047167422,
        "lag_test f": 11.753319,
        "lag_test df1": 2,
        "lag_test df2": 43,
        "lag_test p_value": 8.4717752e-05,
        "lag_test flag": 1,
        "down difference coefficient": 0.75071411,
        "down difference se": 0.47910739,
        "down difference p_value": 0.12430222,
        "down flag": 0,
        "down difference_positive": 1,
        "down up_beta": 0.062434193,
        "down down_beta": 0.8131483,
    }
    plain, lagged = payload["plain"], payload["lagged"]
    summed = lagged["summed_betas"][0]
    down = payload["down_market"]
    from_json = {
        "plain alpha coefficient": plain["alpha"]["coefficient"],
        "plain alpha se": plain["alpha"]["se"],
        "plain alpha p_value": plain["alpha"]["p_value"],
        "lagged alpha coefficient": lagged["alpha"]["coefficient"],
        "lagged alpha se": lagged["alpha"]["se"],
        "summed beta Equity coefficient": summed["coefficient"],
        "summed beta Equity classical_se": summed["classical_se"],
        "summed beta Equity newey_west_se": summed["newey_west_se"],
        "lag_test f": payload["lag_test"]["f"],
        "lag_test df1": payload["lag_test"]["df1"],
        "lag_test df2": payload["lag_test"]["df2"],
        "lag_test p_value": payload["lag_test"]["p_value"],
        "lag_test flag": int(payload["lag_test"]["flag"]),
        "down difference coefficient": down["difference"]["coefficient"],
        "down difference se": down["difference"]["se"],
        "down difference p_value": down["difference"]["p_value"],
        "down flag": int(down["flag"]),
        "down difference_positive": int(down["difference_positive"]),
        "down up_beta": down["up_beta"],
        "down down_beta": down["down_beta"],
    }
    assert summed["name"] == "Equity"
    assert down["flag"] is False
    assert down["difference_positive"] is True
    for label, value in expected.items():
        assert from_json[label] == approx(value), label

    xlsx_path = out_dir / "alpha-check.xlsx"
    assert array_formulas(xlsx_path) == []
    ws = openpyxl.load_workbook(xlsx_path)["summary"]
    rows = _summary_rows(ws)
    solution = _recalculate(xlsx_path)
    prefix = f"'[{xlsx_path.name}]SUMMARY'!"
    for label, value in expected.items():
        cell = f"B{rows[label]}"
        assert str(ws[cell].value).startswith("="), label
        assert _scalar(solution[prefix + cell]) == approx(value), label


def _sheet_entries(payload: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    plain, lagged, down = payload["plain"], payload["lagged"], payload["down_market"]
    lagged_entries: list[dict[str, Any]] = [lagged["alpha"]]
    lag_betas = {(b["name"], b["lag"]): b for b in lagged["lag_betas"]}
    for summed in lagged["summed_betas"]:
        lagged_entries.append(summed)
        lagged_entries.extend(
            lag_betas[(summed["name"], lag)] for lag in range(1, payload["lags"] + 1)
        )
    entries = {
        "plain": [plain["alpha"], *plain["betas"]],
        "lagged": lagged_entries,
    }
    if down["status"] == "computed":
        entries["down"] = [down["alpha"], *down["betas"], down["difference"]]
    return entries


def _summary_expected(payload: dict[str, Any]) -> dict[str, float]:
    expected: dict[str, float] = {"window_months": payload["window"]["months"]}

    def term(prefix: str, entry: dict[str, Any]) -> None:
        for stat in STATS:
            expected[f"{prefix} {stat}"] = entry[stat]

    for label in ("plain", "lagged"):
        term(f"{label} alpha", payload[label]["alpha"])
        expected[f"{label} alpha annualised"] = payload[label]["alpha"]["annualised"]
        expected[f"{label} r_squared"] = payload[label]["r_squared"]
    for beta, summed in zip(
        payload["plain"]["betas"], payload["lagged"]["summed_betas"], strict=True
    ):
        term(f"plain beta {beta['name']}", beta)
        term(f"summed beta {summed['name']}", summed)
    expected["alpha_change"] = payload["alpha_change"]
    lag_test = payload["lag_test"]
    for key in ("f", "df1", "df2", "p_value"):
        expected[f"lag_test {key}"] = lag_test[key]
    expected["lag_test flag"] = float(lag_test["flag"])
    down = payload["down_market"]
    if down["status"] == "computed":
        term("down alpha", down["alpha"])
        expected["down alpha annualised"] = down["alpha"]["annualised"]
        expected["down r_squared"] = down["r_squared"]
        term("down difference", down["difference"])
        expected["down flag"] = float(down["flag"])
        expected["down difference_positive"] = float(down["difference_positive"])
        expected["down up_beta"] = down["up_beta"]
        expected["down down_beta"] = down["down_beta"]
    return expected


def test_alpha_check_workbook_agrees_with_python(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    assert _run(DATA_DIR, out_dir) == 0
    payload = _payload(out_dir)
    xlsx_path = out_dir / "alpha-check.xlsx"
    book = openpyxl.load_workbook(xlsx_path)
    assert book.sheetnames == ["data", "plain", "lagged", "down", "summary"]
    assert book.vba_archive is None
    solution = _recalculate(xlsx_path)

    compared = 0
    for sheet, entries in _sheet_entries(payload).items():
        ws = book[sheet]
        prefix = f"'[{xlsx_path.name}]{sheet.upper()}'!"
        stat_rows = {
            str(ws.cell(row, 1).value): row
            for row in range(1, ws.max_row + 1)
            if ws.cell(row, 1).value in STATS
        }
        assert sorted(stat_rows) == sorted(STATS)
        assert ws.max_column >= 3 + len(entries) - 1
        for index, entry in enumerate(entries):
            for stat in STATS:
                cell = ws.cell(stat_rows[stat], 3 + index)
                assert isinstance(cell.value, str) and cell.value.startswith("="), (
                    sheet,
                    cell.coordinate,
                )
                value = _scalar(solution[prefix + cell.coordinate])
                assert value == approx(entry[stat]), (sheet, cell.coordinate, stat)
                compared += 1
    assert compared == 6 * (3 + 7 + 4)

    ws_summary = book["summary"]
    rows = _summary_rows(ws_summary)
    assert ws_summary[f"B{rows['significance']}"].value == approx(payload["significance"])
    prefix = f"'[{xlsx_path.name}]SUMMARY'!"
    expected = _summary_expected(payload)
    formula_rows = {
        label for label, row in rows.items() if str(ws_summary[f"B{row}"].value).startswith("=")
    }
    assert formula_rows == set(expected)
    for label, value in expected.items():
        cell = f"B{rows[label]}"
        assert str(ws_summary[cell].value).startswith("="), label
        assert _scalar(solution[prefix + cell]) == approx(value), label


def test_alpha_check_workbook_needs_no_array_formulas(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    assert _run(DATA_DIR, out_dir) == 0
    assert array_formulas(out_dir / "alpha-check.xlsx") == []


def _expect_not_computed(
    capsys: pytest.CaptureFixture[str], fund_dir: Path, out_dir: Path, *extra: str
) -> str:
    code = _run(fund_dir, out_dir, *extra)
    output = capsys.readouterr().out
    assert code == 2, (extra, output)
    assert output.startswith("not computed:"), output
    assert not (out_dir / "alpha-check.xlsx").exists()
    assert not (out_dir / "alpha-check.json").exists()
    return output


def test_alpha_check_not_computed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    no_factors = _copy_example(tmp_path / "no_factors")
    (no_factors / "factors.csv").unlink()
    _expect_not_computed(capsys, no_factors, tmp_path / "o1")

    _expect_not_computed(capsys, DATA_DIR, tmp_path / "o2", "--window", "61")

    empty = _copy_example(tmp_path / "empty")
    lines = (empty / "returns.csv").read_text(encoding="utf-8").splitlines()
    lines[30] = lines[30].split(",")[0] + ","
    (empty / "returns.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, empty, tmp_path / "o3")
    assert "2023-06" in output

    short = _copy_example(tmp_path / "short")
    lines = (short / "factors.csv").read_text(encoding="utf-8").splitlines()
    (short / "factors.csv").write_text("\n".join([lines[0], *lines[3:]]) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, short, tmp_path / "o4")
    assert "--window" in output
    assert "2020-12" in output or "2020-11" in output
    assert "Equity" in output

    copy = _copy_example(tmp_path / "copy")
    lines = (copy / "factors.csv").read_text(encoding="utf-8").splitlines()
    rebuilt = ["month,Equity,Copy"] + [
        f"{line.split(',')[0]},{line.split(',')[1]},{line.split(',')[1]}" for line in lines[1:]
    ]
    (copy / "factors.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, copy, tmp_path / "o5")
    assert "linearly dependent" in output

    _expect_not_computed(capsys, DATA_DIR, tmp_path / "o6", "--lags", "4")
    _expect_not_computed(capsys, DATA_DIR, tmp_path / "o7", "--hac-lags", "7")
    _expect_not_computed(capsys, DATA_DIR, tmp_path / "o8", "--significance", "0")
    output = _expect_not_computed(capsys, DATA_DIR, tmp_path / "o9", "--market", "Rates")
    assert "Rates" in output
    output = _expect_not_computed(capsys, DATA_DIR, tmp_path / "o10", "--window", "7" * 5000)
    assert len(output) < 200

    blocked = tmp_path / "blocked"
    blocked.write_text("already here", encoding="utf-8")
    code = _run(DATA_DIR, blocked)
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed: cannot write the output files")
    assert blocked.read_text(encoding="utf-8") == "already here"


def test_alpha_check_refuses_an_exact_fit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A fund the factors reproduce exactly has no residuals: every figure would be rounding."""
    exact = _copy_example(tmp_path / "exact")
    factor_lines = (exact / "factors.csv").read_text(encoding="utf-8").splitlines()
    window = factor_lines[-60:]
    rebuilt = ["month,net_return"] + [",".join(line.split(",")[:2]) for line in window]
    (exact / "returns.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, exact, tmp_path / "o1")
    assert "exactly" in output
    assert "plain" in output


def test_alpha_check_exact_fit_in_the_lagged_or_down_market_regression(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An exact fit that only the lagged or only the down-market regression reaches."""
    factor_lines = (DATA_DIR / "factors.csv").read_text(encoding="utf-8").splitlines()[1:]
    months = [line.split(",")[0] for line in factor_lines]
    equity = [float(line.split(",")[1]) for line in factor_lines]

    # net_return equal to last month's Equity: the plain fit leaves residuals, the lagged does not.
    lagged = _copy_example(tmp_path / "lagged")
    rows = ["month,net_return"] + [f"{months[i]},{equity[i - 1]!r}" for i in range(2, 62)]
    (lagged / "returns.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, lagged, tmp_path / "o1")
    assert "exactly" in output
    assert "lagged" in output

    # net_return equal to Equity plus half of its falls: only the down-market fit is exact.
    down = _copy_example(tmp_path / "down")
    rows = ["month,net_return"] + [
        f"{months[i]},{equity[i] + 0.5 * min(equity[i], 0.0)!r}" for i in range(2, 62)
    ]
    (down / "returns.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    out_dir = tmp_path / "o2"
    assert _run(down, out_dir) == 0
    capsys.readouterr()
    payload = _payload(out_dir)
    assert payload["down_market"]["status"] == "not computed"
    assert "exactly" in payload["down_market"]["reason"]
    assert payload["plain"]["alpha"]["se"] > 0
    book = openpyxl.load_workbook(out_dir / "alpha-check.xlsx")
    assert "down" not in book.sheetnames
    texts = [str(cell.value) for cell in book["summary"]["B"] if cell.value is not None]
    assert any("not computed" in text and "exactly" in text for text in texts)


def test_alpha_check_refuses_a_factor_the_workbook_cannot_invert(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A factor that barely varies keeps full rank in X but makes the workbook's X'X singular."""
    near = _copy_example(tmp_path / "near")
    lines = (near / "factors.csv").read_text(encoding="utf-8").splitlines()
    step = 2.0**-30
    rebuilt = ["month,Equity,Flat"] + [
        f"{line.split(',')[0]},{line.split(',')[1]},"
        f"{0.125 + (step if float(line.split(',')[2]) > 0 else -step)!r}"
        for line in lines[1:]
    ]
    (near / "factors.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, near, tmp_path / "o1")
    assert "nearly" in output
    assert "plain" in output


def test_alpha_check_leaves_no_half_written_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """When the second output cannot be written, the first is not left behind."""
    out_dir = tmp_path / "out"
    (out_dir / "alpha-check.json").mkdir(parents=True)
    code = _run(DATA_DIR, out_dir)
    assert code == 2
    assert capsys.readouterr().out.startswith("not computed: cannot write the output files")
    assert sorted(path.name for path in out_dir.iterdir()) == ["alpha-check.json"]

    # A good pair already in place survives a later run that cannot publish.
    good = tmp_path / "good"
    assert _run(DATA_DIR, good) == 0
    before = (good / "alpha-check.json").read_bytes()
    (good / "alpha-check.xlsx").unlink()
    (good / "alpha-check.xlsx").mkdir()
    capsys.readouterr()
    assert _run(DATA_DIR, good, "--window", "48") == 2
    assert (good / "alpha-check.json").read_bytes() == before
    assert sorted(path.name for path in good.iterdir()) == ["alpha-check.json", "alpha-check.xlsx"]


def test_alpha_check_other_refusals(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Wrongly encoded input files.
    for target in ("returns.csv", "factors.csv"):
        bad = _copy_example(tmp_path / f"enc_{target}")
        text = (bad / target).read_text(encoding="utf-8")
        (bad / target).write_bytes(text.encode("utf-16"))
        _expect_not_computed(capsys, bad, tmp_path / f"o_enc_{target}")

    # No net_return column.
    no_net = _copy_example(tmp_path / "no_net")
    lines = (no_net / "returns.csv").read_text(encoding="utf-8").splitlines()
    lines[0] = "month,gross_return"
    (no_net / "returns.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert "net_return" in _expect_not_computed(capsys, no_net, tmp_path / "o_no_net")

    # Five factor columns.
    five = _copy_example(tmp_path / "five")
    lines = (five / "factors.csv").read_text(encoding="utf-8").splitlines()
    rebuilt = [lines[0] + ",A,B,C"] + [
        f"{line},{0.001 * i},{0.002 * (i % 7)},{0.003 * (i % 5)}"
        for i, line in enumerate(lines[1:])
    ]
    (five / "factors.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    assert "at most 4" in _expect_not_computed(capsys, five, tmp_path / "o_five")

    # Fund returns that do not vary.
    flat = _copy_example(tmp_path / "flat")
    lines = (flat / "returns.csv").read_text(encoding="utf-8").splitlines()
    rebuilt = [lines[0]] + [f"{line.split(',')[0]},0.01" for line in lines[1:]]
    (flat / "returns.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    assert "does not vary" in _expect_not_computed(capsys, flat, tmp_path / "o_flat")

    # A factor that never changes makes the regressors dependent.
    still = _copy_example(tmp_path / "still")
    lines = (still / "factors.csv").read_text(encoding="utf-8").splitlines()
    rebuilt = [lines[0]] + [",".join([*line.split(",")[:2], "0.004"]) for line in lines[1:]]
    (still / "factors.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")
    assert "plain" in _expect_not_computed(capsys, still, tmp_path / "o_still")

    # A factor with no value in a window month names the column and the month.
    gap = _copy_example(tmp_path / "gap")
    lines = (gap / "factors.csv").read_text(encoding="utf-8").splitlines()
    lines[20] = lines[20].rsplit(",", 1)[0] + ","
    (gap / "factors.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    output = _expect_not_computed(capsys, gap, tmp_path / "o_gap")
    assert "Credit" in output and "2022-06" in output and "--window" not in output

    # Bad option values.
    for idx, extra in enumerate(
        (
            ["--window", "35"],
            ["--window", "40.5"],
            ["--lags", "0"],
            ["--lags", "two"],
            ["--hac-lags", "-1"],
            ["--hac-lags", "9" * 5000],
            ["--significance", "1"],
            ["--significance", "nan"],
            ["--significance", "abc"],
            ["--market", "equity"],
            ["--market", "=Equity" * 20],
        )
    ):
        output = _expect_not_computed(capsys, DATA_DIR, tmp_path / f"o_bad_{idx}", *extra)
        assert len(output) < 300

    # A whole number above 2^53 stays exact in the message.
    output = _expect_not_computed(
        capsys, DATA_DIR, tmp_path / "o_big", "--lags", "9007199254740993"
    )
    assert "9007199254740993" in output

    # Direct calls with values argparse would not produce.
    for kwargs in (
        {"window": True},
        {"window": 60.0},
        {"lags": False},
        {"hac_lags": 1.5},
        {"significance": True},
        {"significance": None},
        {"market": 3},
    ):
        options: dict[str, Any] = {
            "window": 60,
            "lags": 2,
            "hac_lags": None,
            "market": None,
            "significance": 0.05,
            **kwargs,
        }
        out_ns = tmp_path / "o_ns"
        assert alpha_check.run(Namespace(fund_dir=DATA_DIR, out=out_ns, **options)) == 2
        assert capsys.readouterr().out.startswith("not computed:")
        assert not out_ns.exists()


def test_alpha_check_down_market_not_computed(tmp_path: Path) -> None:
    fund_dir = _copy_example(tmp_path / "few_down")
    lines = (fund_dir / "factors.csv").read_text(encoding="utf-8").splitlines()
    kept = 0
    rebuilt = [lines[0]]
    for row, line in enumerate(lines[1:]):
        month, equity, credit = line.split(",")
        if row >= 2 and equity.startswith("-"):
            if kept < 5:
                kept += 1
            else:
                equity = equity[1:]
        rebuilt.append(f"{month},{equity},{credit}")
    assert kept == 5
    (fund_dir / "factors.csv").write_text("\n".join(rebuilt) + "\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    assert _run(fund_dir, out_dir) == 0
    payload = _payload(out_dir)
    down = payload["down_market"]
    assert down["status"] == "not computed"
    assert isinstance(down["reason"], str) and "5 months below zero" in down["reason"]
    assert set(down) == {"status", "reason"}
    assert isinstance(payload["plain"]["alpha"]["coefficient"], float)
    assert isinstance(payload["lagged"]["alpha"]["coefficient"], float)
    assert len(payload["lagged"]["summed_betas"]) == 2
    assert isinstance(payload["lag_test"]["f"], float)

    xlsx_path = out_dir / "alpha-check.xlsx"
    assert array_formulas(xlsx_path) == []
    book = openpyxl.load_workbook(xlsx_path)
    assert book.sheetnames == ["data", "plain", "lagged", "summary"]
    ws = book["summary"]
    rows = _summary_rows(ws)
    text = str(ws[f"B{rows['down_market']}"].value)
    assert text.startswith("not computed:")
    assert down["reason"] in text
    assert not any(label.startswith("down ") for label in rows)

    solution = _recalculate(xlsx_path)
    prefix = f"'[{xlsx_path.name}]SUMMARY'!"
    for label, value in _summary_expected(payload).items():
        assert _scalar(solution[f"{prefix}B{rows[label]}"]) == approx(value), label


def test_alpha_check_refuses_unsafe_factor_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for idx, (header, named) in enumerate(
        (
            ("month,=Equity,Credit", "=Equity"),
            ("month,Equity,equity", "equity"),
            ("month,Equity," + "x" * 41, "x" * 41),
            ("month,Equity,Cre/dit", "Cre/dit"),
            ("month,Equity, ", "' '"),
        )
    ):
        fund_dir = _copy_example(tmp_path / f"names_{idx}")
        lines = (fund_dir / "factors.csv").read_text(encoding="utf-8").splitlines()
        lines[0] = header
        (fund_dir / "factors.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        output = _expect_not_computed(capsys, fund_dir, tmp_path / f"o_names_{idx}")
        if named != "' '":
            assert named in output


_ORTHOGONAL_LAG_SHIFTS = tuple(Decimal(step) / Decimal(100) for step in range(25))


def _write_orthogonal_lag_inputs(fund_dir: Path, *, shift: Decimal = Decimal("0.0000")) -> Path:
    """Write 4-decimal CSV inputs where lagged terms add zero exact explanatory power.

    In exact arithmetic the plain residuals are orthogonal to the constant, same-month Equity,
    and both lagged Equity columns, so plain.ssr == lagged.ssr for any constant return shift.
    Because the sign of the tiny IEEE-754 rounding difference depends on BLAS/LAPACK reduction
    order, tests scan ``_ORTHOGONAL_LAG_SHIFTS`` until rounding makes ``plain.ssr < lagged.ssr``.
    """
    equity = (
        "-0.0950",
        "-0.0900",
        "-0.0860",
        "-0.0800",
        "-0.0750",
        "-0.0710",
        "-0.0660",
        "-0.0600",
        "-0.0550",
        "-0.0490",
        "-0.0450",
        "-0.0390",
        "-0.0350",
        "-0.0310",
        "-0.0260",
        "-0.0190",
        "-0.0160",
        "-0.0090",
        "-0.0050",
        "0.0000",
        "0.0040",
        "0.0100",
        "0.0150",
        "0.0190",
        "0.0250",
        "0.0310",
        "0.0350",
        "0.0400",
        "0.0440",
        "0.0500",
        "0.0550",
        "0.0590",
        "0.0650",
        "0.0710",
        "0.0750",
        "0.0810",
        "0.0860",
        "0.0890",
    )
    net_returns = tuple(
        f"{Decimal(value) + shift:.4f}"
        for value in (
            "-0.0809",
            "-0.0744",
            "-0.0703",
            "-0.0665",
            "-0.0611",
            "-0.0550",
            "-0.0501",
            "-0.0439",
            "-0.0399",
            "-0.0341",
            "-0.0300",
            "-0.0259",
            "-0.0211",
            "-0.0141",
            "-0.0109",
            "-0.0040",
            "0.0000",
            "0.0050",
            "0.0091",
            "0.0150",
            "0.0201",
            "0.0241",
            "0.0300",
            "0.0361",
            "0.0399",
            "0.0450",
            "0.0491",
            "0.0549",
            "0.0601",
            "0.0641",
            "0.0699",
            "0.0759",
            "0.0800",
            "0.0859",
            "0.0911",
            "0.0939",
        )
    )
    months_all = [
        f"{2021 + (10 + i) // 12:04d}-{(10 + i) % 12 + 1:02d}" for i in range(len(equity))
    ]
    fund_dir.mkdir(parents=True, exist_ok=True)
    factor_rows = ["month,Equity"] + [
        f"{month},{value}" for month, value in zip(months_all, equity, strict=True)
    ]
    return_rows = ["month,net_return"] + [
        f"{month},{value}" for month, value in zip(months_all[2:], net_returns, strict=True)
    ]
    (fund_dir / "factors.csv").write_text("\n".join(factor_rows) + "\n", encoding="utf-8")
    (fund_dir / "returns.csv").write_text("\n".join(return_rows) + "\n", encoding="utf-8")
    return fund_dir


def test_alpha_check_lag_test_clamps_negative_ssr_diff_in_python(tmp_path: Path) -> None:
    """When rounding makes plain.ssr < lagged.ssr, Python clamps the lag F-statistic at 0."""
    for idx, shift in enumerate(_ORTHOGONAL_LAG_SHIFTS):
        fund_dir = _write_orthogonal_lag_inputs(tmp_path / f"fund_{idx}", shift=shift)
        returns = read_monthly_csv(fund_dir / "returns.csv")
        factors = read_monthly_csv(fund_dir / "factors.csv")
        data = _prepare_inputs(
            returns,
            factors,
            window=36,
            lags=2,
            hac_lags_raw=None,
            market_raw=None,
            significance=0.05,
        )
        plain_fit = regress(data.y, _plain_columns(data), data.hac_lags)
        lagged_fit = regress(data.y, _lagged_columns(data), data.hac_lags)
        if plain_fit.ssr - lagged_fit.ssr >= 0.0:
            continue

        out_dir = tmp_path / f"out_{idx}"
        assert _run(fund_dir, out_dir, "--window", "36") == 0
        lag_test = _payload(out_dir)["lag_test"]
        assert lag_test["f"] == 0.0
        assert lag_test["p_value"] == 1.0
        assert lag_test["flag"] is False
        return

    pytest.fail("no 4-decimal orthogonal-lag shift produced plain.ssr < lagged.ssr in Python")


def test_alpha_check_lag_test_clamps_negative_ssr_diff_in_workbook(tmp_path: Path) -> None:
    """When rounding makes plain!SSR < lagged!SSR, workbook lag_test returns f=0, p=1, flag=0."""
    for idx, shift in enumerate(_ORTHOGONAL_LAG_SHIFTS):
        fund_dir = _write_orthogonal_lag_inputs(tmp_path / f"fund_{idx}", shift=shift)
        out_dir = tmp_path / f"out_{idx}"
        assert _run(fund_dir, out_dir, "--window", "36") == 0

        xlsx_path = out_dir / "alpha-check.xlsx"
        book = openpyxl.load_workbook(xlsx_path)
        solution = _recalculate(xlsx_path)

        ssr_cells: dict[str, float] = {}
        for sheet in ("plain", "lagged"):
            ws = book[sheet]
            ssr_row = next(
                row for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "SSR"
            )
            ssr_cells[sheet] = _scalar(solution[f"'[{xlsx_path.name}]{sheet.upper()}'!C{ssr_row}"])
        if ssr_cells["plain"] - ssr_cells["lagged"] >= 0.0:
            continue

        assert array_formulas(xlsx_path) == []
        ws_summary = book["summary"]
        rows = _summary_rows(ws_summary)
        prefix = f"'[{xlsx_path.name}]SUMMARY'!"
        for label in ("lag_test f", "lag_test p_value", "lag_test flag"):
            assert str(ws_summary[f"B{rows[label]}"].value).startswith("="), label
        assert _scalar(solution[f"{prefix}B{rows['lag_test f']}"]) == 0.0
        assert _scalar(solution[f"{prefix}B{rows['lag_test p_value']}"]) == 1.0
        assert _scalar(solution[f"{prefix}B{rows['lag_test flag']}"]) == 0.0
        return

    pytest.fail("no 4-decimal orthogonal-lag shift produced plain!SSR < lagged!SSR in workbook")


def test_cli_list_includes_alpha_check(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.strip().startswith("alpha-check:") for line in lines)
