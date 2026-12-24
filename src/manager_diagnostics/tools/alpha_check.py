"""Alpha check: a factor regression with lagged betas, Newey-West errors and a down-market term."""

from __future__ import annotations

import csv
import json
import math
import re
from argparse import ArgumentParser, Namespace
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from scipy.stats import f as f_dist
from scipy.stats import t as t_dist

from manager_diagnostics.inputs import InputError, MonthlyTable, month_index, read_monthly_csv

SUMMARY = (
    "Regresses monthly returns on factors with lagged betas, Newey-West standard errors "
    "and a down-market term."
)

_MIN_WINDOW = 36
_DEFAULT_WINDOW = 60
_DEFAULT_LAGS = 2
_MIN_LAGS = 1
_MAX_LAGS = 3
_MIN_HAC_LAGS = 0
_MAX_HAC_LAGS = 6
_MAX_FACTORS = 4
_MIN_SIDE_MONTHS = 6
# A residual sum of squares this small beside the total is rounding, not a fit: returns carry at
# most a few significant digits, so a real regression leaves far more than this.
_EXACT_FIT_RATIO = 1e-20
# The workbook inverts X'X, whose condition number is the square of X's. Above this bound its
# inverse can lose the digits the comparison with Python relies on, or fail outright, while the
# rank of X still looks full.
_MAX_XTX_CONDITION = 1e10
_INT_PATTERN = re.compile(r"^[+-]?\d+$")
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9 _-]{1,40}$")
_STATS = ("coefficient", "classical_se", "newey_west_se", "se", "t", "p_value")


class NotComputedError(ValueError):
    """Raised when inputs or options prevent computing the alpha check."""


@dataclass(frozen=True)
class RegressionFit:
    """An ordinary least squares fit with classical and Newey-West standard errors."""

    coefficients: tuple[float, ...]
    classical_se: tuple[float, ...]
    newey_west_se: tuple[float, ...]
    ssr: float
    r_squared: float


@dataclass(frozen=True)
class AlphaCheckInputs:
    """The window and the regressor values the three regressions are fitted on."""

    months: tuple[str, ...]
    y: tuple[float, ...]
    factors: tuple[str, ...]
    same: dict[str, tuple[float, ...]]
    lagged: dict[str, tuple[tuple[float, ...], ...]]
    lags: int
    hac_lags: int
    significance: float
    market: str


def default_hac_lags(n: int) -> int:
    """Return ``floor(4 * (n / 100) ^ (2 / 9))``, the default number of Newey-West lags."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError(f"n must be a whole number of 1 or more (got {n!r})")
    exponent: float = (n / 100.0) ** (2.0 / 9.0)
    return math.floor(4.0 * exponent)


def regress(y: Sequence[float], columns: Sequence[Sequence[float]], hac_lags: int) -> RegressionFit:
    """Fit ``y`` on ``columns`` (constant included) by ordinary least squares.

    The coefficients come from ``numpy.linalg.lstsq``. The variance matrices use the
    pseudo-inverse of the regressor matrix, so neither goes through an inverse of ``X'X``
    built the way the workbook builds it.
    """
    if isinstance(hac_lags, bool) or not isinstance(hac_lags, int) or hac_lags < 0:
        raise ValueError(f"hac_lags must be a whole number of 0 or more (got {hac_lags!r})")
    target = np.asarray(y, dtype=np.float64)
    x = np.column_stack([np.asarray(col, dtype=np.float64) for col in columns])
    n, k = x.shape
    if target.shape != (n,):
        raise ValueError("y and every column must have the same length")
    if n <= k:
        raise ValueError(f"{n} observations cannot fit {k} parameters")
    if int(np.linalg.matrix_rank(x)) < k:
        raise ValueError("the regressors are linearly dependent")

    beta, *_ = np.linalg.lstsq(x, target, rcond=None)
    residuals = target - x @ beta
    ssr = float(residuals @ residuals)
    pinv = np.linalg.pinv(x)
    xtx_inv = pinv @ pinv.T
    s2 = ssr / (n - k)
    classical = np.sqrt(s2 * np.diag(xtx_inv))

    scores = x * residuals[:, None]
    s_matrix = scores.T @ scores
    for h in range(1, hac_lags + 1):
        weight = 1.0 - h / (hac_lags + 1.0)
        cross = scores[h:].T @ scores[:-h]
        s_matrix = s_matrix + weight * (cross + cross.T)
    variance = (n / (n - k)) * (xtx_inv @ s_matrix @ xtx_inv)
    newey_west = np.sqrt(np.diag(variance))

    deviations = target - float(np.mean(target))
    r_squared = 1.0 - ssr / float(deviations @ deviations)
    return RegressionFit(
        coefficients=tuple(float(v) for v in beta),
        classical_se=tuple(float(v) for v in classical),
        newey_west_se=tuple(float(v) for v in newey_west),
        ssr=ssr,
        r_squared=r_squared,
    )


def add_arguments(parser: ArgumentParser) -> None:
    """Register CLI options for ``manager-diagnostics alpha-check``."""
    parser.add_argument(
        "--fund-dir", type=Path, required=True, help="Folder holding returns.csv and factors.csv"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="Folder for alpha-check.xlsx and alpha-check.json"
    )
    parser.add_argument(
        "--window",
        default=_DEFAULT_WINDOW,
        help="Trailing window length in months (default: 60, at least 36)",
    )
    parser.add_argument(
        "--lags", default=_DEFAULT_LAGS, help="Lags of each factor (default: 2, from 1 to 3)"
    )
    parser.add_argument(
        "--hac-lags",
        default=None,
        help="Newey-West lags (default: floor(4 * (n / 100) ^ (2 / 9)), from 0 to 6)",
    )
    parser.add_argument(
        "--market",
        default=None,
        help="Factor column used for the down-market term (default: the first factor)",
    )
    parser.add_argument(
        "--significance",
        default=0.05,
        help="Significance level strictly between 0 and 1 (default: 0.05)",
    )


def _shown(raw: Any) -> str:
    text = repr(raw)
    return f"{text[:37]}..." if len(text) > 40 else text


def _parse_whole(raw: Any, name: str, *, minimum: int, maximum: int | None = None) -> int:
    bound = f"from {minimum} to {maximum}" if maximum is not None else f"of {minimum} or more"
    message = f"{name} must be a whole number {bound} (got {_shown(raw)})"
    if isinstance(raw, bool):
        raise NotComputedError(message)
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not _INT_PATTERN.fullmatch(text):
            raise NotComputedError(message)
        try:
            value = int(text)
        except ValueError as error:
            # Python refuses to convert a number of several thousand digits.
            raise NotComputedError(message) from error
    else:
        raise NotComputedError(message)
    if value < minimum or (maximum is not None and value > maximum):
        raise NotComputedError(message)
    return value


def _parse_significance(raw: Any) -> float:
    message = f"--significance must be strictly between 0 and 1 (got {_shown(raw)})"
    if isinstance(raw, bool):
        raise NotComputedError(message)
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif isinstance(raw, str):
        try:
            value = float(raw.strip())
        except ValueError as error:
            raise NotComputedError(message) from error
    else:
        raise NotComputedError(message)
    if not math.isfinite(value) or not 0.0 < value < 1.0:
        raise NotComputedError(message)
    return value


def _validate_factor_names(names: Sequence[str]) -> None:
    seen: set[str] = set()
    for name in names:
        if not name.strip() or not _NAME_PATTERN.fullmatch(name):
            raise NotComputedError(
                f"unsafe factor column name {name!r}: must be 1 to 40 letters, digits, "
                "spaces, hyphens or underscores"
            )
        folded = name.casefold()
        if folded in seen:
            raise NotComputedError(f"factor column name {name!r} is duplicated (ignoring case)")
        seen.add(folded)


def _is_constant(values: Sequence[float]) -> bool:
    arr = np.asarray(values, dtype=np.float64)
    return float(np.min(arr)) == float(np.max(arr))


def _prepare_inputs(
    returns: MonthlyTable,
    factors: MonthlyTable,
    *,
    window: int,
    lags: int,
    hac_lags_raw: Any,
    market_raw: Any,
    significance: float,
) -> AlphaCheckInputs:
    if "net_return" not in returns.columns:
        raise NotComputedError("returns.csv has no net_return column")
    names = list(factors.columns)
    if len(names) > _MAX_FACTORS:
        raise NotComputedError(
            f"factors.csv has {len(names)} factor columns; at most {_MAX_FACTORS} are allowed"
        )
    _validate_factor_names(names)
    if market_raw is None:
        market = names[0]
    elif isinstance(market_raw, str) and market_raw in factors.columns:
        market = market_raw
    else:
        available = ", ".join(names)
        raise NotComputedError(
            f"--market {_shown(market_raw)} names no column of factors.csv; columns: {available}"
        )
    if len(returns.months) < window:
        raise NotComputedError(
            f"returns.csv has {len(returns.months)} rows; window of {window} required"
        )

    months = returns.months[-window:]
    raw_y = returns.column("net_return")[-window:]
    empty = [month for month, value in zip(months, raw_y, strict=True) if value is None]
    if empty:
        raise NotComputedError(f"net_return is empty in window month(s): {', '.join(empty)}")
    y = tuple(float(value) for value in raw_y if value is not None)
    if _is_constant(y):
        raise NotComputedError("net_return does not vary in the window")

    position = {month_index(month): idx for idx, month in enumerate(factors.months)}
    first_window = month_index(months[0])

    def value_at(name: str, index: int) -> float:
        idx = position.get(index)
        value = None if idx is None else factors.columns[name][idx]
        if value is None:
            label = f"{index // 12:04d}-{index % 12 + 1:02d}"
            if index < first_window:
                raise NotComputedError(
                    f"factor {name!r} has no value in {label}, one of the {lags} month(s) "
                    "before the window that the lagged regression needs; a smaller --window "
                    "or earlier months in factors.csv would fix it"
                )
            raise NotComputedError(f"factor {name!r} has no value in window month {label}")
        return float(value)

    indices = [month_index(month) for month in months]
    same: dict[str, tuple[float, ...]] = {}
    lagged: dict[str, tuple[tuple[float, ...], ...]] = {}
    for name in names:
        same[name] = tuple(value_at(name, index) for index in indices)
        lagged[name] = tuple(
            tuple(value_at(name, index - lag) for index in indices) for lag in range(1, lags + 1)
        )

    if hac_lags_raw is None:
        hac_lags = default_hac_lags(window)
        hac_lags = min(max(hac_lags, _MIN_HAC_LAGS), _MAX_HAC_LAGS)
    else:
        hac_lags = _parse_whole(
            hac_lags_raw, "--hac-lags", minimum=_MIN_HAC_LAGS, maximum=_MAX_HAC_LAGS
        )
    return AlphaCheckInputs(
        months=months,
        y=y,
        factors=tuple(names),
        same=same,
        lagged=lagged,
        lags=lags,
        hac_lags=hac_lags,
        significance=significance,
        market=market,
    )


def _plain_columns(data: AlphaCheckInputs) -> list[tuple[float, ...]]:
    return [tuple([1.0] * len(data.y)), *(data.same[name] for name in data.factors)]


def _lagged_columns(data: AlphaCheckInputs) -> list[tuple[float, ...]]:
    columns = [tuple([1.0] * len(data.y))]
    for name in data.factors:
        columns.append(data.same[name])
        for lag_values in data.lagged[name]:
            columns.append(tuple(a - b for a, b in zip(lag_values, data.same[name], strict=True)))
    return columns


def _down_columns(data: AlphaCheckInputs) -> list[tuple[float, ...]]:
    return [*_plain_columns(data), tuple(min(v, 0.0) for v in data.same[data.market])]


def _is_exact_fit(fit: RegressionFit, y: Sequence[float]) -> bool:
    """True when the regressors reproduce ``y`` to rounding, so no residual is left to measure."""
    target = np.asarray(y, dtype=np.float64)
    deviations = target - float(np.mean(target))
    return fit.ssr <= _EXACT_FIT_RATIO * float(deviations @ deviations)


def _exact_fit_reason(label: str) -> str:
    return (
        f"the regressors of the {label} regression reproduce net_return exactly, so there are "
        "no residuals to estimate a standard error from"
    )


def _workbook_cannot_invert(x: Any) -> bool:
    """True when X'X, the matrix the workbook inverts, is too close to singular to trust."""
    condition = float(np.linalg.cond(x.T @ x))
    return not math.isfinite(condition) or condition > _MAX_XTX_CONDITION


def _near_dependent_reason(label: str) -> str:
    return (
        f"the regressors of the {label} regression are too nearly linearly dependent for the "
        "workbook to invert (for example a factor that barely changes or two almost identical "
        "factors)"
    )


def _fit_or_refuse(
    data: AlphaCheckInputs, columns: Sequence[Sequence[float]], label: str
) -> RegressionFit:
    x = np.column_stack([np.asarray(col, dtype=np.float64) for col in columns])
    if int(np.linalg.matrix_rank(x)) < x.shape[1]:
        raise NotComputedError(
            f"the regressors of the {label} regression are linearly dependent "
            "(for example a factor that never changes or two identical factors)"
        )
    if _workbook_cannot_invert(x):
        raise NotComputedError(_near_dependent_reason(label))
    fit = regress(data.y, columns, data.hac_lags)
    if _is_exact_fit(fit, data.y):
        raise NotComputedError(_exact_fit_reason(label))
    return fit


def _entry(fit: RegressionFit, index: int, df: int, **extra: Any) -> dict[str, Any]:
    coefficient = fit.coefficients[index]
    se = max(fit.classical_se[index], fit.newey_west_se[index])
    t_value = coefficient / se
    return {
        **extra,
        "coefficient": coefficient,
        "classical_se": fit.classical_se[index],
        "newey_west_se": fit.newey_west_se[index],
        "se": se,
        "t": t_value,
        "p_value": float(2.0 * t_dist.sf(abs(t_value), df)),
    }


def _alpha_entry(fit: RegressionFit, df: int) -> dict[str, Any]:
    entry = _entry(fit, 0, df)
    entry["annualised"] = 12.0 * entry["coefficient"]
    return entry


def compute_payload(data: AlphaCheckInputs) -> dict[str, Any]:
    """Fit the three regressions and assemble the ``alpha-check.json`` dictionary."""
    n = len(data.y)
    n_factors = len(data.factors)
    plain_cols = _plain_columns(data)
    lagged_cols = _lagged_columns(data)
    plain = _fit_or_refuse(data, plain_cols, "plain")
    lagged = _fit_or_refuse(data, lagged_cols, "lagged")
    k_plain, k_lagged = len(plain_cols), len(lagged_cols)
    df_plain, df_lagged = n - k_plain, n - k_lagged

    lag_betas: list[dict[str, Any]] = []
    summed: list[dict[str, Any]] = []
    for f_idx, name in enumerate(data.factors):
        base = 1 + f_idx * (1 + data.lags)
        summed.append(_entry(lagged, base, df_lagged, name=name))
        for lag in range(1, data.lags + 1):
            lag_betas.append(_entry(lagged, base + lag, df_lagged, name=name, lag=lag))

    q = n_factors * data.lags
    f_value = ((plain.ssr - lagged.ssr) / q) / (lagged.ssr / df_lagged)
    f_p = float(f_dist.sf(f_value, q, df_lagged))

    plain_alpha = _alpha_entry(plain, df_plain)
    lagged_alpha = _alpha_entry(lagged, df_lagged)
    payload: dict[str, Any] = {
        "window": {"first_month": data.months[0], "last_month": data.months[-1], "months": n},
        "factors": list(data.factors),
        "lags": data.lags,
        "hac_lags": data.hac_lags,
        "significance": data.significance,
        "market": data.market,
        "plain": {
            "observations": n,
            "parameters": k_plain,
            "r_squared": plain.r_squared,
            "alpha": plain_alpha,
            "betas": [
                _entry(plain, 1 + i, df_plain, name=name) for i, name in enumerate(data.factors)
            ],
        },
        "lagged": {
            "observations": n,
            "parameters": k_lagged,
            "r_squared": lagged.r_squared,
            "alpha": lagged_alpha,
            "summed_betas": summed,
            "lag_betas": lag_betas,
        },
        "lag_test": {
            "f": f_value,
            "df1": q,
            "df2": df_lagged,
            "p_value": f_p,
            "flag": f_p < data.significance,
        },
        "alpha_change": plain_alpha["coefficient"] - lagged_alpha["coefficient"],
        "down_market": _down_market(data),
    }
    return payload


def _down_market(data: AlphaCheckInputs) -> dict[str, Any]:
    market = data.same[data.market]
    below = sum(1 for v in market if v < 0.0)
    at_or_above = len(market) - below
    if below < _MIN_SIDE_MONTHS or at_or_above < _MIN_SIDE_MONTHS:
        return {
            "status": "not computed",
            "reason": (
                f"the market factor {data.market} has {below} months below zero and "
                f"{at_or_above} at or above zero in the window; at least {_MIN_SIDE_MONTHS} "
                "of each are needed"
            ),
        }
    columns = _down_columns(data)
    x = np.column_stack([np.asarray(col, dtype=np.float64) for col in columns])
    if int(np.linalg.matrix_rank(x)) < x.shape[1]:
        return {
            "status": "not computed",
            "reason": "the regressors of the down-market regression are linearly dependent",
        }
    if _workbook_cannot_invert(x):
        return {"status": "not computed", "reason": _near_dependent_reason("down-market")}
    fit = regress(data.y, columns, data.hac_lags)
    if _is_exact_fit(fit, data.y):
        return {"status": "not computed", "reason": _exact_fit_reason("down-market")}
    n, k = len(data.y), len(columns)
    df = n - k
    difference = _entry(fit, k - 1, df)
    market_pos = 1 + data.factors.index(data.market)
    up_beta = fit.coefficients[market_pos]
    return {
        "status": "computed",
        "market": data.market,
        "observations": n,
        "parameters": k,
        "r_squared": fit.r_squared,
        "alpha": _alpha_entry(fit, df),
        "betas": [_entry(fit, 1 + i, df, name=name) for i, name in enumerate(data.factors)],
        "difference": difference,
        "up_beta": up_beta,
        "down_beta": up_beta + difference["coefficient"],
        "flag": difference["p_value"] < data.significance,
        "difference_positive": difference["coefficient"] > 0.0,
    }


# --- workbook ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class SheetCells:
    """Where a regression sheet holds its results, for the summary formulas to point at."""

    sheet: str
    rows: dict[str, int]
    columns: tuple[str, ...]
    stat_cells: dict[str, str]

    def ref(self, stat: str, index: int) -> str:
        """Return ``sheet!cell`` for a result row (``coefficient``, ``se``...) and regressor."""
        return f"{self.sheet}!{self.columns[index]}{self.rows[stat]}"


def _write_data_sheet(ws: Worksheet, data: AlphaCheckInputs) -> dict[tuple[str, int], str]:
    """Write the window as values; return the column letter of each (factor, lag)."""
    ws.cell(1, 1, "month")
    ws.cell(1, 2, "net_return")
    columns: dict[tuple[str, int], str] = {}
    col = 3
    for name in data.factors:
        columns[(name, 0)] = get_column_letter(col)
        ws.cell(1, col, name)
        for row, value in enumerate(data.same[name], start=2):
            ws.cell(row, col, value)
        col += 1
    for name in data.factors:
        for lag in range(1, data.lags + 1):
            columns[(name, lag)] = get_column_letter(col)
            ws.cell(1, col, f"{name} lag {lag}")
            for row, value in enumerate(data.lagged[name][lag - 1], start=2):
                ws.cell(row, col, value)
            col += 1
    for row, (month, value) in enumerate(zip(data.months, data.y, strict=True), start=2):
        ws.cell(row, 1, month)
        ws.cell(row, 2, value)
    return columns


def _write_regression_sheet(
    ws: Worksheet,
    n: int,
    hac_lags: int,
    regressors: Sequence[tuple[str, Callable[[int], str]]],
) -> SheetCells:
    """Write one regression as live formulas: X'X, its inverse, fit, and both error kinds."""
    k = len(regressors)
    first, last = 2, n + 1
    xc = [get_column_letter(3 + j) for j in range(k)]
    fit_col = get_column_letter(3 + k)
    res_col = get_column_letter(4 + k)
    sc = [get_column_letter(5 + k + j) for j in range(k)]
    title = ws.title

    def col_range(letter: str, start: int = first, end: int = last) -> str:
        return f"${letter}${start}:${letter}${end}"

    def row_range(row: int) -> str:
        return f"${xc[0]}${row}:${xc[-1]}${row}"

    ws.cell(1, 1, "month")
    ws.cell(1, 2, "net_return")
    for j, (label, _) in enumerate(regressors):
        ws.cell(1, 3 + j, label)
        ws.cell(1, 5 + k + j, f"score {label}")
    ws.cell(1, 3 + k, "fitted")
    ws.cell(1, 4 + k, "residual")

    cursor = last + 2
    xtx_top = cursor + 1
    xty_row = xtx_top + k
    inv_top = xty_row + 1
    coef_row = inv_top + k
    rows: dict[str, int] = {"coefficient": coef_row}

    for r in range(first, last + 1):
        ws.cell(r, 1, f"=data!A{r}")
        ws.cell(r, 2, f"=data!B{r}")
        for j, (_, formula) in enumerate(regressors):
            ws.cell(r, 3 + j, formula(r))
        ws.cell(r, 3 + k, f"=SUMPRODUCT({row_range(coef_row)},{xc[0]}{r}:{xc[-1]}{r})")
        ws.cell(r, 4 + k, f"=B{r}-{fit_col}{r}")
        for j in range(k):
            ws.cell(r, 5 + k + j, f"={res_col}{r}*{xc[j]}{r}")

    ws.cell(cursor, 1, "X'X")
    for j, (label, _) in enumerate(regressors):
        ws.cell(cursor, 3 + j, label)
    for i in range(k):
        ws.cell(xtx_top + i, 1, f"X'X {regressors[i][0]}")
        for j in range(k):
            ws.cell(
                xtx_top + i,
                3 + j,
                f"=SUMPRODUCT({col_range(xc[i])},{col_range(xc[j])})",
            )
    ws.cell(xty_row, 1, "X'y")
    for j in range(k):
        ws.cell(xty_row, 3 + j, f"=SUMPRODUCT({col_range(xc[j])},{col_range('B')})")
    xtx_block = f"${xc[0]}${xtx_top}:${xc[-1]}${xtx_top + k - 1}"
    for i in range(k):
        ws.cell(inv_top + i, 1, f"inverse {regressors[i][0]}")
        for j in range(k):
            ws.cell(inv_top + i, 3 + j, f"=INDEX(MINVERSE({xtx_block}),{i + 1},{j + 1})")
    ws.cell(coef_row, 1, "coefficient")
    for j in range(k):
        ws.cell(coef_row, 3 + j, f"=SUMPRODUCT({row_range(inv_top + j)},{row_range(xty_row)})")

    stat_row = coef_row + 1
    stat_cells: dict[str, str] = {}
    stat_labels = ("n", "k", "df", "SSR", "s2", "R-squared", "H")
    for offset, label in enumerate(stat_labels):
        stat_cells[label] = f"$C${stat_row + offset}"
    stat_values: dict[str, str | int] = {
        "n": f"=COUNT({col_range('B')})",
        "k": f"=COUNT({row_range(coef_row)})",
        "df": f"={stat_cells['n']}-{stat_cells['k']}",
        "SSR": f"=SUMSQ({col_range(res_col)})",
        "s2": f"={stat_cells['SSR']}/{stat_cells['df']}",
        "R-squared": f"=1-{stat_cells['SSR']}/DEVSQ({col_range('B')})",
        "H": hac_lags,
    }
    for offset, label in enumerate(stat_labels):
        ws.cell(stat_row + offset, 1, label)
        ws.cell(stat_row + offset, 3, stat_values[label])
    cursor = stat_row + len(stat_labels)

    rows["classical_se"] = cursor
    ws.cell(cursor, 1, "classical_se")
    for j in range(k):
        ws.cell(cursor, 3 + j, f"=SQRT({stat_cells['s2']}*{xc[j]}{inv_top + j})")
    cursor += 1

    weight_cells: list[str] = []
    for h in range(1, hac_lags + 1):
        ws.cell(cursor, 1, f"weight {h}")
        ws.cell(cursor, 2, h)
        ws.cell(cursor, 3, f"=1-B{cursor}/({stat_cells['H']}+1)")
        weight_cells.append(f"$C${cursor}")
        cursor += 1

    s_top = cursor
    for i in range(k):
        ws.cell(s_top + i, 1, f"S {regressors[i][0]}")
        for j in range(k):
            terms = [f"SUMPRODUCT({col_range(sc[i])},{col_range(sc[j])})"]
            for h, weight in enumerate(weight_cells, start=1):
                later_i = col_range(sc[i], first + h, last)
                earlier_j = col_range(sc[j], first, last - h)
                earlier_i = col_range(sc[i], first, last - h)
                later_j = col_range(sc[j], first + h, last)
                terms.append(
                    f"{weight}*(SUMPRODUCT({later_i},{earlier_j})"
                    f"+SUMPRODUCT({earlier_i},{later_j}))"
                )
            ws.cell(s_top + i, 3 + j, "=" + "+".join(terms))
    p_top = s_top + k
    for i in range(k):
        ws.cell(p_top + i, 1, f"inverse*S {regressors[i][0]}")
        for j in range(k):
            ws.cell(
                p_top + i, 3 + j, f"=SUMPRODUCT({row_range(inv_top + i)},{row_range(s_top + j)})"
            )
    cursor = p_top + k

    n_cell, k_cell = stat_cells["n"], stat_cells["k"]
    result_rows: list[tuple[str, Callable[[int], str]]] = [
        (
            "newey_west_variance",
            lambda j: f"={n_cell}/({n_cell}-{k_cell})"
            f"*SUMPRODUCT({row_range(p_top + j)},{row_range(inv_top + j)})",
        ),
        ("newey_west_se", lambda j: f"=SQRT({xc[j]}{rows['newey_west_variance']})"),
        (
            "se",
            lambda j: f"=MAX({xc[j]}{rows['classical_se']},{xc[j]}{rows['newey_west_se']})",
        ),
        ("t", lambda j: f"={xc[j]}{rows['coefficient']}/{xc[j]}{rows['se']}"),
        ("p_value", lambda j: f"=TDIST(ABS({xc[j]}{rows['t']}),{stat_cells['df']},2)"),
    ]
    for label, make in result_rows:
        rows[label] = cursor
        ws.cell(cursor, 1, label)
        for j in range(k):
            ws.cell(cursor, 3 + j, make(j))
        cursor += 1

    return SheetCells(
        sheet=title,
        rows=rows,
        columns=tuple(xc),
        stat_cells={label: f"{title}!{cell}" for label, cell in stat_cells.items()},
    )


class _Summary:
    """Appends ``label | value`` rows to the summary sheet."""

    def __init__(self, ws: Worksheet) -> None:
        self.ws = ws
        self.row = 1
        self.add("metric", "value")

    def add(self, label: str, value: Any) -> int:
        self.ws.cell(self.row, 1, label)
        self.ws.cell(self.row, 2, value)
        self.row += 1
        return self.row - 1

    def term(self, prefix: str, cells: SheetCells, index: int) -> dict[str, int]:
        return {stat: self.add(f"{prefix} {stat}", f"={cells.ref(stat, index)}") for stat in _STATS}


def _write_summary_sheet(
    ws: Worksheet,
    data: AlphaCheckInputs,
    payload: dict[str, Any],
    plain: SheetCells,
    lagged: SheetCells,
    down: SheetCells | None,
) -> None:
    summary = _Summary(ws)
    sig_row = summary.add("significance", data.significance)
    sig = f"$B${sig_row}"
    summary.add("window_first_month", data.months[0])
    summary.add("window_last_month", data.months[-1])
    summary.add("window_months", f"={plain.stat_cells['n']}")
    summary.add("factors", ", ".join(data.factors))
    summary.add("market", data.market)

    alpha_rows: dict[str, dict[str, int]] = {}
    for label, cells in (("plain", plain), ("lagged", lagged)):
        alpha_rows[label] = summary.term(f"{label} alpha", cells, 0)
        summary.add(f"{label} alpha annualised", f"=12*B{alpha_rows[label]['coefficient']}")
        summary.add(f"{label} r_squared", f"={cells.stat_cells['R-squared']}")
    for f_idx, name in enumerate(data.factors):
        summary.term(f"plain beta {name}", plain, 1 + f_idx)
        summary.term(f"summed beta {name}", lagged, 1 + f_idx * (1 + data.lags))
    summary.add(
        "alpha_change",
        f"=B{alpha_rows['plain']['coefficient']}-B{alpha_rows['lagged']['coefficient']}",
    )

    ssr_plain, ssr_lagged = plain.stat_cells["SSR"], lagged.stat_cells["SSR"]
    df1_row = summary.add("lag_test df1", f"={lagged.stat_cells['k']}-{plain.stat_cells['k']}")
    df2_row = summary.add("lag_test df2", f"={lagged.stat_cells['df']}")
    f_row = summary.add(
        "lag_test f", f"=(({ssr_plain}-{ssr_lagged})/B{df1_row})/({ssr_lagged}/B{df2_row})"
    )
    p_row = summary.add("lag_test p_value", f"=FDIST(B{f_row},B{df1_row},B{df2_row})")
    summary.add("lag_test flag", f"=IF(B{p_row}<{sig},1,0)")

    if down is None:
        summary.add("down_market", f"not computed: {payload['down_market']['reason']}")
        return
    k_down = payload["down_market"]["parameters"]
    down_alpha = summary.term("down alpha", down, 0)
    summary.add("down alpha annualised", f"=12*B{down_alpha['coefficient']}")
    summary.add("down r_squared", f"={down.stat_cells['R-squared']}")
    diff = summary.term("down difference", down, k_down - 1)
    summary.add("down flag", f"=IF(B{diff['p_value']}<{sig},1,0)")
    summary.add("down difference_positive", f"=IF(B{diff['coefficient']}>0,1,0)")
    up_row = summary.add(
        "down up_beta", f"={down.ref('coefficient', 1 + data.factors.index(data.market))}"
    )
    summary.add("down down_beta", f"=B{up_row}+B{diff['coefficient']}")


def write_workbook(path: Path, data: AlphaCheckInputs, payload: dict[str, Any]) -> None:
    """Write ``alpha-check.xlsx`` with ``data``, ``plain``, ``lagged``, ``down``, ``summary``."""
    book = Workbook()
    ws_data = book.active
    assert ws_data is not None
    ws_data.title = "data"
    cols = _write_data_sheet(ws_data, data)
    n = len(data.y)

    def same(name: str) -> Callable[[int], str]:
        return lambda r: f"=data!{cols[(name, 0)]}{r}"

    def diff(name: str, lag: int) -> Callable[[int], str]:
        return lambda r: f"=data!{cols[(name, lag)]}{r}-data!{cols[(name, 0)]}{r}"

    constant: tuple[str, Callable[[int], str]] = ("constant", lambda r: "=1")
    plain_regs = [constant, *((name, same(name)) for name in data.factors)]
    lagged_regs = [constant]
    for name in data.factors:
        lagged_regs.append((f"{name} summed", same(name)))
        lagged_regs.extend(
            (f"{name} lag {lag}", diff(name, lag)) for lag in range(1, data.lags + 1)
        )

    plain = _write_regression_sheet(book.create_sheet("plain"), n, data.hac_lags, plain_regs)
    lagged = _write_regression_sheet(book.create_sheet("lagged"), n, data.hac_lags, lagged_regs)
    down: SheetCells | None = None
    if payload["down_market"]["status"] == "computed":
        market_col = cols[(data.market, 0)]
        down_regs = [
            *plain_regs,
            ("down difference", lambda r: f"=MIN(data!{market_col}{r},0)"),
        ]
        down = _write_regression_sheet(book.create_sheet("down"), n, data.hac_lags, down_regs)
    _write_summary_sheet(book.create_sheet("summary"), data, payload, plain, lagged, down)
    book.save(path)


def _publish(out_dir: Path, data: AlphaCheckInputs, payload: dict[str, Any]) -> None:
    """Write both outputs, or neither: each is staged beside its final name, then moved in."""
    out_dir.mkdir(parents=True, exist_ok=True)
    finals = (out_dir / "alpha-check.xlsx", out_dir / "alpha-check.json")
    for final in finals:
        if final.is_dir():
            raise IsADirectoryError(f"{final} is a folder, not a file")
    staged = tuple(final.with_name(f".{final.name}.staging") for final in finals)
    try:
        write_workbook(staged[0], data, payload)
        staged[1].write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        for source, final in zip(staged, finals, strict=True):
            source.replace(final)
    finally:
        for source in staged:
            source.unlink(missing_ok=True)


def run(args: Namespace) -> int:
    """Execute the alpha check and return the process exit code."""
    fund_dir: Path = args.fund_dir
    out_dir: Path = args.out
    try:
        window = _parse_whole(args.window, "--window", minimum=_MIN_WINDOW)
        lags = _parse_whole(args.lags, "--lags", minimum=_MIN_LAGS, maximum=_MAX_LAGS)
        if args.hac_lags is not None:
            _parse_whole(args.hac_lags, "--hac-lags", minimum=_MIN_HAC_LAGS, maximum=_MAX_HAC_LAGS)
        significance = _parse_significance(args.significance)
        returns = read_monthly_csv(fund_dir / "returns.csv")
        factors = read_monthly_csv(fund_dir / "factors.csv")
        data = _prepare_inputs(
            returns,
            factors,
            window=window,
            lags=lags,
            hac_lags_raw=args.hac_lags,
            market_raw=args.market,
            significance=significance,
        )
        payload = compute_payload(data)
    except (OSError, UnicodeDecodeError, csv.Error, InputError, NotComputedError) as error:
        print(f"not computed: {error}")
        return 2

    try:
        _publish(out_dir, data, payload)
    except OSError as error:
        print(f"not computed: cannot write the output files: {error}")
        return 2
    return 0
