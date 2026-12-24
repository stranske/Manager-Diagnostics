"""Marking checks: serial correlation in reported monthly returns, set beside peers."""

from __future__ import annotations

import csv
import json
import math
import re
from argparse import ArgumentParser, Namespace
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from scipy.stats import chi2

from manager_diagnostics.inputs import InputError, MonthlyTable, read_monthly_csv

SUMMARY = (
    "Tests reported monthly returns for serial correlation and compares the result with peers."
)

_MIN_WINDOW = 36
_MIN_LAGS = 1
_MAX_LAGS = 6
_INT_PATTERN = re.compile(r"^[+-]?\d+$")
_PEER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9 _-]{1,40}$")


class NotComputedError(ValueError):
    """Raised when inputs or options prevent computing the marking checks."""


@dataclass(frozen=True)
class SeriesCheck:
    """Ljung-Box serial correlation result for a single return series."""

    name: str
    autocorrelations: list[float]
    q: float
    p_value: float
    flag: bool


@dataclass(frozen=True)
class MarkingChecksResult:
    """Complete result of the marking checks over the selected window."""

    months: tuple[str, ...]
    lags: int
    alpha: float
    fund_returns: tuple[float, ...]
    fund_check: SeriesCheck
    first_lag_positive: bool
    peers_status: str
    peers_reason: str | None
    complete_peer_returns: dict[str, tuple[float, ...]]
    peer_checks: tuple[SeriesCheck, ...]
    incomplete_peers: tuple[str, ...]
    constant_peers: tuple[str, ...]
    flagged_count: int | None
    flagged_share: float | None
    expected_by_chance: float | None


def add_arguments(parser: ArgumentParser) -> None:
    """Register CLI options for ``manager-diagnostics marking-checks``."""
    parser.add_argument(
        "--fund-dir",
        type=Path,
        required=True,
        help="Folder holding returns.csv and optional peers.csv",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Folder for marking-checks.xlsx and marking-checks.json",
    )
    parser.add_argument(
        "--window",
        default=60,
        help="Trailing window length in months (default: 60, at least 36)",
    )
    parser.add_argument(
        "--lags",
        default=3,
        help="Number of autocorrelation lags (default: 3, from 1 to 6)",
    )
    parser.add_argument(
        "--alpha",
        default=0.05,
        help="Significance level strictly between 0 and 1 (default: 0.05)",
    )


def _is_constant(values: Sequence[float]) -> bool:
    if not values:
        return True
    arr = np.asarray(values, dtype=np.float64)
    if float(np.min(arr)) == float(np.max(arr)):
        return True
    deviations = arr - float(np.mean(arr))
    return float(np.dot(deviations, deviations)) == 0.0


def autocorrelations(series: Sequence[float], lags: int) -> list[float]:
    """Compute sample autocorrelations ``rho_1`` through ``rho_lags``."""
    if isinstance(lags, bool) or not isinstance(lags, int) or lags < 1:
        raise ValueError(f"lags must be a whole number of 1 or more (got {lags!r})")
    values = np.asarray(series, dtype=np.float64)
    if values.ndim != 1 or values.size <= lags:
        raise ValueError(f"series length ({values.size}) must exceed lags ({lags})")
    if not bool(np.all(np.isfinite(values))):
        raise ValueError("series must contain only finite numbers")
    if float(np.min(values)) == float(np.max(values)):
        raise ValueError("series does not vary")

    mean = float(np.mean(values))
    deviations = values - mean
    denom = float(np.dot(deviations, deviations))
    if denom == 0.0:
        raise ValueError("series does not vary")

    return [
        float(np.dot(deviations[lag:], deviations[:-lag]) / denom) for lag in range(1, lags + 1)
    ]


def ljung_box(series: Sequence[float], lags: int) -> tuple[list[float], float, float]:
    """Return ``(autocorrelations, Q, p_value)`` for the Ljung-Box test."""
    rhos = autocorrelations(series, lags)
    n = len(series)
    q = float(sum((n * (n + 2) / (n - k)) * (rho * rho) for k, rho in enumerate(rhos, start=1)))
    p_value = float(chi2.sf(q, lags))
    return rhos, q, p_value


def _parse_whole(
    raw: Any,
    name: str,
    *,
    minimum: int,
    maximum: int | None = None,
) -> int:
    bound = f"from {minimum} to {maximum}" if maximum is not None else f"of {minimum} or more"
    shown = repr(raw)
    if len(shown) > 40:
        shown = f"{shown[:37]}..."
    message = f"{name} must be a whole number {bound} (got {shown})"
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


def _parse_alpha(raw: Any) -> float:
    message = f"--alpha must be strictly between 0 and 1 (got {raw!r})"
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

    if not math.isfinite(value) or not (0.0 < value < 1.0):
        raise NotComputedError(message)
    return value


def _validate_peer_names(names: Sequence[str]) -> None:
    seen: set[str] = set()
    for name in names:
        if not name or not name.strip() or not _PEER_NAME_PATTERN.fullmatch(name):
            raise NotComputedError(
                f"unsafe peer column name {name!r}: must be 1 to 40 letters, digits, "
                "spaces, hyphens or underscores"
            )
        folded = name.casefold()
        if folded in seen:
            raise NotComputedError(f"peer column name {name!r} is duplicated (ignoring case)")
        seen.add(folded)


def _compute_marking_checks(
    returns: MonthlyTable,
    peers: MonthlyTable | None,
    *,
    window: int,
    lags: int,
    alpha: float,
) -> MarkingChecksResult:
    if "net_return" not in returns.columns:
        raise NotComputedError("returns.csv has no net_return column")
    if len(returns.months) < window:
        raise NotComputedError(
            f"returns.csv has {len(returns.months)} rows; window of {window} required"
        )

    window_months = returns.months[-window:]
    raw_fund = returns.column("net_return")[-window:]
    missing_months = [
        month for month, value in zip(window_months, raw_fund, strict=True) if value is None
    ]
    if missing_months:
        joined = ", ".join(missing_months)
        raise NotComputedError(f"fund net_return is empty in window month(s): {joined}")

    fund_returns = tuple(float(value) for value in raw_fund if value is not None)
    if _is_constant(fund_returns):
        raise NotComputedError("fund net_return does not vary in the window")

    fund_rhos, fund_q, fund_p = ljung_box(fund_returns, lags)
    fund_check = SeriesCheck(
        name="fund",
        autocorrelations=fund_rhos,
        q=fund_q,
        p_value=fund_p,
        flag=fund_p < alpha,
    )
    first_lag_positive = fund_rhos[0] > 0.0

    complete_returns: dict[str, tuple[float, ...]] = {}
    incomplete: list[str] = []
    constant: list[str] = []

    if peers is None:
        peers_status = "not computed"
        peers_reason: str | None = "peers.csv is not present"
    else:
        _validate_peer_names(list(peers.columns))
        peer_month_idx = {month: idx for idx, month in enumerate(peers.months)}
        for name, column in peers.columns.items():
            aligned = [
                column[peer_month_idx[month]] if month in peer_month_idx else None
                for month in window_months
            ]
            if any(value is None for value in aligned):
                incomplete.append(name)
                continue
            series = tuple(float(value) for value in aligned if value is not None)
            if _is_constant(series):
                constant.append(name)
                continue
            complete_returns[name] = series

        if complete_returns:
            peers_status = "computed"
            peers_reason = None
        else:
            peers_status = "not computed"
            peers_reason = "no complete peers in window"

    peer_checks: list[SeriesCheck] = []
    for name, series in complete_returns.items():
        rhos, q_val, p_val = ljung_box(series, lags)
        peer_checks.append(
            SeriesCheck(
                name=name,
                autocorrelations=rhos,
                q=q_val,
                p_value=p_val,
                flag=p_val < alpha,
            )
        )

    if peer_checks:
        flagged = sum(1 for item in peer_checks if item.flag)
        flagged_count: int | None = flagged
        flagged_share: float | None = flagged / len(peer_checks)
        expected_by_chance: float | None = alpha * len(peer_checks)
    else:
        flagged_count = None
        flagged_share = None
        expected_by_chance = None

    return MarkingChecksResult(
        months=window_months,
        lags=lags,
        alpha=alpha,
        fund_returns=fund_returns,
        fund_check=fund_check,
        first_lag_positive=first_lag_positive,
        peers_status=peers_status,
        peers_reason=peers_reason,
        complete_peer_returns=complete_returns,
        peer_checks=tuple(peer_checks),
        incomplete_peers=tuple(incomplete),
        constant_peers=tuple(constant),
        flagged_count=flagged_count,
        flagged_share=flagged_share,
        expected_by_chance=expected_by_chance,
    )


def build_json_payload(result: MarkingChecksResult) -> dict[str, Any]:
    """Assemble the ``marking-checks.json`` output dictionary."""
    peers_payload: dict[str, Any] = {
        "status": result.peers_status,
        "complete_count": len(result.peer_checks),
        "incomplete": list(result.incomplete_peers),
        "constant": list(result.constant_peers),
        "flagged_count": result.flagged_count,
        "flagged_share": result.flagged_share,
        "expected_by_chance": result.expected_by_chance,
        "rows": [
            {
                "name": item.name,
                "autocorrelations": item.autocorrelations,
                "q": item.q,
                "p_value": item.p_value,
                "flag": item.flag,
            }
            for item in result.peer_checks
        ],
    }
    if result.peers_reason is not None:
        peers_payload["reason"] = result.peers_reason

    return {
        "window": {
            "first_month": result.months[0],
            "last_month": result.months[-1],
            "months": len(result.months),
        },
        "lags": result.lags,
        "alpha": result.alpha,
        "fund": {
            "autocorrelations": result.fund_check.autocorrelations,
            "q": result.fund_check.q,
            "p_value": result.fund_check.p_value,
            "flag": result.fund_check.flag,
            "first_lag_positive": result.first_lag_positive,
        },
        "peers": peers_payload,
    }


def write_workbook(path: Path, result: MarkingChecksResult) -> None:
    """Write ``marking-checks.xlsx`` with ``data``, ``checks`` and ``summary`` sheets."""
    book = Workbook()
    ws_data = book.active
    assert ws_data is not None
    ws_data.title = "data"

    series_entries: list[tuple[str, tuple[float, ...]]] = [("fund", result.fund_returns)]
    series_entries.extend(result.complete_peer_returns.items())

    n_months = len(result.months)
    last_data_row = 1 + n_months
    lags = result.lags

    ws_data.cell(1, 1, "month")
    for row_idx, month in enumerate(result.months, start=2):
        ws_data.cell(row_idx, 1, month)

    for idx, (name, values) in enumerate(series_entries):
        col = 2 + idx
        ws_data.cell(1, col, name)
        for row_idx, value in enumerate(values, start=2):
            ws_data.cell(row_idx, col, value)

    ws_checks = book.create_sheet(title="checks")
    check_headers = [
        "series",
        "n",
        "mean",
        "devsq",
        *(f"rho_{lag}" for lag in range(1, lags + 1)),
        "q",
        "p_value",
        "flag",
    ]
    for col_idx, header in enumerate(check_headers, start=1):
        ws_checks.cell(1, col_idx, header)

    q_col_idx = 5 + lags
    p_col_idx = 6 + lags
    flag_col_idx = 7 + lags
    q_col = get_column_letter(q_col_idx)
    p_col = get_column_letter(p_col_idx)
    flag_col = get_column_letter(flag_col_idx)

    for idx, (name, _) in enumerate(series_entries):
        row = 2 + idx
        data_col = get_column_letter(2 + idx)
        data_range = f"data!{data_col}2:{data_col}{last_data_row}"

        ws_checks.cell(row, 1, name)
        ws_checks.cell(row, 2, f"=COUNT({data_range})")
        ws_checks.cell(row, 3, f"=AVERAGE({data_range})")
        ws_checks.cell(row, 4, f"=DEVSQ({data_range})")

        rho_terms: list[str] = []
        for lag in range(1, lags + 1):
            rho_col_idx = 4 + lag
            rho_col = get_column_letter(rho_col_idx)
            later = f"data!{data_col}{2 + lag}:{data_col}{last_data_row}"
            earlier = f"data!{data_col}2:{data_col}{last_data_row - lag}"
            ws_checks.cell(
                row,
                rho_col_idx,
                f"=SUMPRODUCT({later}-C{row},{earlier}-C{row})/D{row}",
            )
            rho_terms.append(f"{rho_col}{row}^2/(B{row}-{lag})")

        ws_checks.cell(row, q_col_idx, f"=B{row}*(B{row}+2)*({'+'.join(rho_terms)})")
        ws_checks.cell(row, p_col_idx, f"=CHIDIST({q_col}{row},{lags})")
        ws_checks.cell(row, flag_col_idx, f"=IF({p_col}{row}<summary!$B$2,1,0)")

    ws_summary = book.create_sheet(title="summary")
    ws_summary.cell(1, 1, "metric")
    ws_summary.cell(1, 2, "value")
    ws_summary.cell(2, 1, "alpha")
    ws_summary.cell(2, 2, result.alpha)

    ws_summary.cell(3, 1, "fund_q")
    ws_summary.cell(3, 2, f"=checks!{q_col}2")
    ws_summary.cell(4, 1, "fund_p_value")
    ws_summary.cell(4, 2, f"=checks!{p_col}2")
    ws_summary.cell(5, 1, "fund_flag")
    ws_summary.cell(5, 2, f"=checks!{flag_col}2")
    ws_summary.cell(6, 1, "fund_rho_1")
    ws_summary.cell(6, 2, "=checks!E2")
    ws_summary.cell(7, 1, "fund_first_lag_positive")
    ws_summary.cell(7, 2, "=IF(checks!E2>0,1,0)")

    if result.peer_checks:
        last_check_row = 1 + len(series_entries)
        ws_summary.cell(8, 1, "complete_peers")
        ws_summary.cell(8, 2, f"=COUNT(checks!B3:B{last_check_row})")
        ws_summary.cell(9, 1, "flagged_peers")
        ws_summary.cell(9, 2, f"=SUM(checks!{flag_col}3:{flag_col}{last_check_row})")
        ws_summary.cell(10, 1, "flagged_share")
        ws_summary.cell(10, 2, "=B9/B8")
        ws_summary.cell(11, 1, "expected_by_chance")
        ws_summary.cell(11, 2, "=$B$2*B8")
        meta_row = 13
    else:
        reason = result.peers_reason or "no complete peers"
        ws_summary.cell(8, 1, "peers")
        ws_summary.cell(8, 2, f"not computed: {reason}")
        meta_row = 10

    ws_summary.cell(meta_row, 1, "window_first_month")
    ws_summary.cell(meta_row, 2, result.months[0])
    ws_summary.cell(meta_row + 1, 1, "window_last_month")
    ws_summary.cell(meta_row + 1, 2, result.months[-1])
    ws_summary.cell(meta_row + 2, 1, "window_months")
    ws_summary.cell(meta_row + 2, 2, "=checks!B2")
    ws_summary.cell(meta_row + 3, 1, "incomplete_peers")
    ws_summary.cell(meta_row + 3, 2, ", ".join(result.incomplete_peers) or "none")
    ws_summary.cell(meta_row + 4, 1, "constant_peers")
    ws_summary.cell(meta_row + 4, 2, ", ".join(result.constant_peers) or "none")

    book.save(path)


def run(args: Namespace) -> int:
    """Execute the marking checks diagnostic and return the process exit code."""
    fund_dir: Path = args.fund_dir
    out_dir: Path = args.out
    returns_path = fund_dir / "returns.csv"
    peers_path = fund_dir / "peers.csv"

    try:
        window = _parse_whole(args.window, "--window", minimum=_MIN_WINDOW)
        lags = _parse_whole(args.lags, "--lags", minimum=_MIN_LAGS, maximum=_MAX_LAGS)
        alpha = _parse_alpha(args.alpha)
        returns = read_monthly_csv(returns_path)
        peers = read_monthly_csv(peers_path) if peers_path.exists() else None
        result = _compute_marking_checks(
            returns,
            peers,
            window=window,
            lags=lags,
            alpha=alpha,
        )
    except (
        OSError,
        UnicodeDecodeError,
        csv.Error,
        InputError,
        NotComputedError,
    ) as error:
        print(f"not computed: {error}")
        return 2

    payload = build_json_payload(result)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        write_workbook(out_dir / "marking-checks.xlsx", result)
        (out_dir / "marking-checks.json").write_text(
            json.dumps(payload, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        print(f"not computed: cannot write the output files: {error}")
        return 2
    return 0
