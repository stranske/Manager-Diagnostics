"""Peer rank diagnostic: compounded-return rank, bounds for incomplete peers, and bootstrap range.

Implements the seven-step calculation documented in ``docs/methods/peer-rank.md``.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import openpyxl
from openpyxl.cell.cell import Cell
from openpyxl.utils import get_column_letter

from manager_diagnostics.inputs import InputError, MonthlyTable, month_index, read_monthly_csv
from manager_diagnostics.outputs import publish_pair

SUMMARY = (
    "Rank a fund's compounded return among peers, with resampling range and incomplete-peer bounds."
)

MIN_COMPLETE_PEERS = 8
QUARTILE_ORDER = ("top", "second", "third", "bottom")
QUARTILE_SHARE_NUMERATOR = 4
QUARTILE_SHARE_DENOMINATOR = 5  # 80% threshold expressed exactly as 4 / 5


class NotComputedError(ValueError):
    """Raised when step 1 or step 2 prevents a peer rank from being computed."""


@dataclass(frozen=True)
class RankResult:
    """Outputs of steps 1 to 5: window selection, peer classification, rank, and bounds."""

    months: tuple[str, ...]
    fund_returns: tuple[float, ...]
    complete_peer_returns: dict[str, tuple[float, ...]]
    incomplete_peer_returns: dict[str, tuple[float | None, ...]]
    ignored_peers: tuple[str, ...]
    stopped_or_late_peers: tuple[str, ...]
    fund_growth: float
    fund_annual_return: float
    peer_growth: dict[str, float]
    peer_annual_return: dict[str, float]
    rank: int
    rank_of: int
    peers_higher: int
    peers_lower: int
    peers_equal: int
    peers_beaten: float
    percentile: float
    worst_percentile: float
    best_percentile: float
    worst_rank: int
    best_rank: int


@dataclass(frozen=True)
class ResamplingResult:
    """Outputs of steps 6 and 7: circular block bootstrap range and quartile decision."""

    window_months: int
    block_length: int
    resamples: int
    seed: int
    percentile_p5: float
    percentile_p95: float
    range_width: float
    quartile_shares: dict[str, float]
    quartile: str
    quartile_reason: str | None


def _growth_and_annual_return(series: tuple[float, ...]) -> tuple[float, float]:
    """Compute compounded growth factor and annualised return ``perf.annual_return``."""
    growth = float(np.prod(1.0 + np.asarray(series, dtype=np.float64)))
    if growth < 0.0:
        raise NotComputedError("compounded wealth factor is negative and cannot be annualised")
    annual = float(growth ** (12.0 / len(series)) - 1.0)
    return growth, annual


def quartile_for_percentile(percentile: float) -> str:
    """Map a 0-to-100 percentile (100 is best) to its quartile label."""
    if percentile >= 75.0:
        return "top"
    if percentile >= 50.0:
        return "second"
    if percentile >= 25.0:
        return "third"
    return "bottom"


def compute_peer_rank(
    returns: MonthlyTable,
    peers: MonthlyTable,
    *,
    window: int = 36,
    as_of: str | None = None,
) -> RankResult:
    """Run steps 1 to 5 (window, peer classification, measure, rank/percentile, bounds)."""
    if window < 1:
        raise NotComputedError(f"window must be at least 1 month (got {window})")

    target_as_of = as_of if as_of is not None else returns.months[-1]
    month_index(target_as_of)

    try:
        end_idx = returns.months.index(target_as_of)
    except ValueError as error:
        raise NotComputedError(f"fund has no row for as-of month {target_as_of}") from error

    start_idx = end_idx - window + 1
    if start_idx < 0:
        raise NotComputedError(
            f"only {end_idx + 1} months available ending at {target_as_of}; {window} required"
        )

    window_months = returns.months[start_idx : end_idx + 1]
    raw_fund = returns.column("net_return")[start_idx : end_idx + 1]
    missing_months = [
        month for month, value in zip(window_months, raw_fund, strict=True) if value is None
    ]
    if missing_months:
        joined = ", ".join(missing_months)
        raise NotComputedError(f"fund net_return is empty in window month(s): {joined}")

    fund_returns = tuple(float(value) for value in raw_fund if value is not None)

    peer_month_idx = {month: idx for idx, month in enumerate(peers.months)}
    complete: dict[str, tuple[float, ...]] = {}
    incomplete: dict[str, tuple[float | None, ...]] = {}
    ignored: list[str] = []
    stopped_or_late: list[str] = []

    for name, column in peers.columns.items():
        aligned = tuple(
            column[peer_month_idx[month]] if month in peer_month_idx else None
            for month in window_months
        )
        present = [value for value in aligned if value is not None]
        if not present:
            ignored.append(name)
        elif len(present) == window:
            complete[name] = tuple(float(value) for value in present)
        else:
            incomplete[name] = aligned
            if aligned[-1] is None:
                stopped_or_late.append(name)

    if len(complete) < MIN_COMPLETE_PEERS:
        raise NotComputedError(
            f"only {len(complete)} complete peers in window {window_months[0]} to "
            f"{window_months[-1]} (at least {MIN_COMPLETE_PEERS} required)"
        )

    fund_growth, fund_annual = _growth_and_annual_return(fund_returns)
    peer_growth: dict[str, float] = {}
    peer_annual: dict[str, float] = {}
    for name, series in complete.items():
        growth, annual = _growth_and_annual_return(series)
        peer_growth[name] = growth
        peer_annual[name] = annual

    peers_higher = sum(1 for value in peer_annual.values() if value > fund_annual)
    peers_lower = sum(1 for value in peer_annual.values() if value < fund_annual)
    peers_equal = sum(1 for value in peer_annual.values() if value == fund_annual)

    complete_count = len(complete)
    incomplete_count = len(incomplete)
    rank = 1 + peers_higher
    peers_beaten = peers_lower + 0.5 * peers_equal
    percentile = 100.0 * peers_beaten / complete_count

    total_active = complete_count + incomplete_count
    worst_percentile = 100.0 * peers_beaten / total_active
    best_percentile = 100.0 * (peers_beaten + incomplete_count) / total_active

    return RankResult(
        months=window_months,
        fund_returns=fund_returns,
        complete_peer_returns=complete,
        incomplete_peer_returns=incomplete,
        ignored_peers=tuple(ignored),
        stopped_or_late_peers=tuple(stopped_or_late),
        fund_growth=fund_growth,
        fund_annual_return=fund_annual,
        peer_growth=peer_growth,
        peer_annual_return=peer_annual,
        rank=rank,
        rank_of=complete_count + 1,
        peers_higher=peers_higher,
        peers_lower=peers_lower,
        peers_equal=peers_equal,
        peers_beaten=peers_beaten,
        percentile=percentile,
        worst_percentile=worst_percentile,
        best_percentile=best_percentile,
        worst_rank=rank + incomplete_count,
        best_rank=rank,
    )


def resample_peer_rank(
    result: RankResult,
    *,
    block: int = 3,
    resamples: int = 2000,
    seed: int = 0,
) -> ResamplingResult:
    """Run step 6 (joint circular block bootstrap) and step 7 (quartile rule)."""
    if block < 1:
        raise ValueError(f"block length must be at least 1 (got {block})")
    if resamples < 1:
        raise ValueError(f"resamples must be at least 1 (got {resamples})")

    window = len(result.months)
    fund_arr = np.asarray(result.fund_returns, dtype=np.float64)
    peer_matrix = np.column_stack(
        [np.asarray(series, dtype=np.float64) for series in result.complete_peer_returns.values()]
    )
    complete_count = peer_matrix.shape[1]

    rng = np.random.default_rng(seed)
    n_blocks = math.ceil(window / block)
    offsets = np.arange(block)
    starts = rng.integers(0, window, size=(resamples, n_blocks))
    indices = ((starts[:, :, None] + offsets[None, None, :]) % window).reshape(resamples, -1)[
        :, :window
    ]

    fund_draws = fund_arr[indices]
    peer_draws = peer_matrix[indices]

    exponent = 12.0 / window
    fund_ann = np.prod(1.0 + fund_draws, axis=1) ** exponent - 1.0
    peer_ann = np.prod(1.0 + peer_draws, axis=1) ** exponent - 1.0

    lower = np.sum(peer_ann < fund_ann[:, None], axis=1)
    equal = np.sum(peer_ann == fund_ann[:, None], axis=1)
    percentiles = 100.0 * (lower + 0.5 * equal) / complete_count

    p5, p95 = (float(value) for value in np.percentile(percentiles, [5, 95]))

    counts = {
        "top": int(np.sum(percentiles >= 75.0)),
        "second": int(np.sum((percentiles >= 50.0) & (percentiles < 75.0))),
        "third": int(np.sum((percentiles >= 25.0) & (percentiles < 50.0))),
        "bottom": int(np.sum(percentiles < 25.0)),
    }
    shares = {label: counts[label] / resamples for label in QUARTILE_ORDER}

    dominant = max(QUARTILE_ORDER, key=lambda label: counts[label])
    dominant_ok = counts[dominant] * QUARTILE_SHARE_DENOMINATOR >= (
        resamples * QUARTILE_SHARE_NUMERATOR
    )
    worst_q = quartile_for_percentile(result.worst_percentile)
    best_q = quartile_for_percentile(result.best_percentile)
    bounds_ok = worst_q == dominant and best_q == dominant

    if dominant_ok and bounds_ok:
        quartile = dominant
        reason: str | None = None
    else:
        reasons: list[str] = []
        if not dominant_ok:
            reasons.append(
                f"highest quartile share is {shares[dominant]:.1%} ({dominant}), below 80.0%"
            )
        if worst_q != best_q:
            reasons.append(
                f"incomplete-peer bounds ({result.worst_percentile:.1f} to "
                f"{result.best_percentile:.1f}) span multiple quartiles ({worst_q} to {best_q})"
            )
        elif not bounds_ok:
            reasons.append(
                f"incomplete-peer bounds fall in {worst_q} quartile while resampling favors "
                f"{dominant}"
            )
        quartile = "not determined"
        reason = "; ".join(reasons)

    return ResamplingResult(
        window_months=window,
        block_length=block,
        resamples=resamples,
        seed=seed,
        percentile_p5=p5,
        percentile_p95=p95,
        range_width=p95 - p5,
        quartile_shares=shares,
        quartile=quartile,
        quartile_reason=reason,
    )


def build_json_payload(result: RankResult, resampling: ResamplingResult) -> dict[str, Any]:
    """Assemble the JSON output dictionary covering every number and peer list."""
    return {
        "tool": "peer-rank",
        "window": {
            "months": len(result.months),
            "first_month": result.months[0],
            "last_month": result.months[-1],
        },
        "fund": {
            "growth": result.fund_growth,
            "annual_return": result.fund_annual_return,
        },
        "peers": {
            "complete_count": len(result.complete_peer_returns),
            "incomplete_count": len(result.incomplete_peer_returns),
            "ignored_count": len(result.ignored_peers),
            "complete": {
                name: {
                    "growth": result.peer_growth[name],
                    "annual_return": result.peer_annual_return[name],
                }
                for name in result.complete_peer_returns
            },
            "incomplete": list(result.incomplete_peer_returns),
            "stopped_or_late": list(result.stopped_or_late_peers),
            "ignored": list(result.ignored_peers),
        },
        "rank": {
            "rank": result.rank,
            "of": result.rank_of,
            "peers_higher": result.peers_higher,
            "peers_lower": result.peers_lower,
            "peers_equal": result.peers_equal,
            "peers_beaten": result.peers_beaten,
            "percentile": result.percentile,
            "worst_percentile": result.worst_percentile,
            "best_percentile": result.best_percentile,
            "worst_rank": result.worst_rank,
            "best_rank": result.best_rank,
            "bounds_of": result.rank_of + len(result.incomplete_peer_returns),
        },
        "resampling": {
            "method": "circular_block_bootstrap",
            "window_months": resampling.window_months,
            "block_length": resampling.block_length,
            "resamples": resampling.resamples,
            "seed": resampling.seed,
            "percentile_p5": resampling.percentile_p5,
            "percentile_p95": resampling.percentile_p95,
            "range_width": resampling.range_width,
            "quartile_shares": dict(resampling.quartile_shares),
        },
        "quartile": resampling.quartile,
        "quartile_reason": resampling.quartile_reason,
    }


_FORMULA_PREFIX_CHARS = "=+-@"


def _write_user_text(cell: Cell, text: str) -> None:
    """Store user-controlled text as a literal string, not an Excel formula."""
    cell.value = text
    if text[:1] in _FORMULA_PREFIX_CHARS:
        cell.data_type = "s"


def write_workbook(path: Path, result: RankResult, resampling: ResamplingResult) -> None:
    """Write ``peer-rank.xlsx`` with ``data``, live-formula ``rank``, and ``resampling`` sheets."""
    workbook = openpyxl.Workbook()
    ws_data = workbook.active
    assert ws_data is not None
    ws_data.title = "data"

    entities: list[tuple[str, tuple[float | None, ...]]] = [("fund", result.fund_returns)]
    entities.extend((name, values) for name, values in result.complete_peer_returns.items())
    entities.extend((name, values) for name, values in result.incomplete_peer_returns.items())

    window = len(result.months)
    n_entities = len(entities)
    factor_offset = n_entities + 3  # blank separator column between returns and 1 + r factors

    ws_data.cell(1, 1, "month")
    for row_idx, month in enumerate(result.months, start=2):
        ws_data.cell(row_idx, 1, month)

    for entity_idx, (name, series) in enumerate(entities):
        ret_col = 2 + entity_idx
        fac_col = factor_offset + entity_idx
        ret_letter = get_column_letter(ret_col)
        _write_user_text(ws_data.cell(1, ret_col), name)
        ws_data.cell(1, fac_col, f"1+{name}")
        for row_idx, value in enumerate(series, start=2):
            if value is not None:
                ws_data.cell(row_idx, ret_col, value)
            ws_data.cell(
                row_idx,
                fac_col,
                f"=IF(ISNUMBER({ret_letter}{row_idx}),1+{ret_letter}{row_idx},1)",
            )

    ws_rank = workbook.create_sheet("rank")
    headers = (
        "entity",
        "status",
        "months",
        "growth",
        "annual_return",
        "beats_fund",
        "beaten_by_fund",
        "tied_with_fund",
        "incomplete_flag",
    )
    for col_idx, header in enumerate(headers, start=1):
        ws_rank.cell(1, col_idx, header)

    last_data_row = window + 1
    for row_idx, (name, _) in enumerate(entities, start=2):
        entity_idx = row_idx - 2
        ret_letter = get_column_letter(2 + entity_idx)
        fac_letter = get_column_letter(factor_offset + entity_idx)
        _write_user_text(ws_rank.cell(row_idx, 1), name)
        ws_rank.cell(row_idx, 3, f"=COUNT(data!{ret_letter}2:{ret_letter}{last_data_row})")
        if row_idx == 2:
            ws_rank.cell(row_idx, 2, "fund")
            ws_rank.cell(row_idx, 4, f"=PRODUCT(data!{fac_letter}2:{fac_letter}{last_data_row})")
            ws_rank.cell(row_idx, 5, f"=D{row_idx}^(12/C{row_idx})-1")
        else:
            ws_rank.cell(
                row_idx,
                2,
                f'=IF(C{row_idx}=$C$2,"complete",IF(C{row_idx}>0,"incomplete","ignored"))',
            )
            ws_rank.cell(
                row_idx,
                4,
                f'=IF(C{row_idx}=$C$2,PRODUCT(data!{fac_letter}2:{fac_letter}{last_data_row}),"")',
            )
            ws_rank.cell(
                row_idx,
                5,
                f'=IF(C{row_idx}=$C$2,D{row_idx}^(12/C{row_idx})-1,"")',
            )
            ws_rank.cell(row_idx, 6, f"=IF(C{row_idx}=$C$2,IF(E{row_idx}>$E$2,1,0),0)")
            ws_rank.cell(row_idx, 7, f"=IF(C{row_idx}=$C$2,IF(E{row_idx}<$E$2,1,0),0)")
            ws_rank.cell(row_idx, 8, f"=IF(C{row_idx}=$C$2,IF(E{row_idx}=$E$2,1,0),0)")
            ws_rank.cell(row_idx, 9, f"=IF(AND(C{row_idx}>0,C{row_idx}<$C$2),1,0)")

    last_peer_row = 1 + n_entities
    summary_header_row = last_peer_row + 2
    s0 = summary_header_row + 1  # complete_peers row
    ws_rank.cell(summary_header_row, 1, "metric")
    ws_rank.cell(summary_header_row, 2, "value")

    summary_formulas = (
        ("complete_peers", f"=COUNT(E3:E{last_peer_row})"),
        ("incomplete_peers", f"=SUM(I3:I{last_peer_row})"),
        ("rank", f"=1+SUM(F3:F{last_peer_row})"),
        ("rank_of", f"=1+B{s0}"),
        ("peers_beaten", f"=SUM(G3:G{last_peer_row})+0.5*SUM(H3:H{last_peer_row})"),
        ("percentile", f"=100*B{s0 + 4}/B{s0}"),
        ("worst_percentile", f"=100*B{s0 + 4}/(B{s0}+B{s0 + 1})"),
        ("best_percentile", f"=100*(B{s0 + 4}+B{s0 + 1})/(B{s0}+B{s0 + 1})"),
        ("worst_rank", f"=B{s0 + 2}+B{s0 + 1}"),
        ("best_rank", f"=B{s0 + 2}"),
    )
    for offset, (label, formula) in enumerate(summary_formulas):
        ws_rank.cell(s0 + offset, 1, label)
        ws_rank.cell(s0 + offset, 2, formula)

    ws_resamp = workbook.create_sheet("resampling")
    ws_resamp.cell(1, 1, "Python calculation: not a formula")
    ws_resamp.cell(2, 1, "field")
    ws_resamp.cell(2, 2, "value")
    resampling_rows: tuple[tuple[str, Any], ...] = (
        ("window_first_month", result.months[0]),
        ("window_last_month", result.months[-1]),
        ("W", resampling.window_months),
        ("L", resampling.block_length),
        ("B", resampling.resamples),
        ("seed", resampling.seed),
        ("percentile_p5", resampling.percentile_p5),
        ("percentile_p95", resampling.percentile_p95),
        ("range_width", resampling.range_width),
        ("share_top_quartile", resampling.quartile_shares["top"]),
        ("share_second_quartile", resampling.quartile_shares["second"]),
        ("share_third_quartile", resampling.quartile_shares["third"]),
        ("share_bottom_quartile", resampling.quartile_shares["bottom"]),
        ("quartile", resampling.quartile),
        ("quartile_reason", resampling.quartile_reason or ""),
        ("incomplete_peers", ", ".join(result.incomplete_peer_returns)),
        ("stopped_or_late_peers", ", ".join(result.stopped_or_late_peers)),
    )
    for offset, (label, value) in enumerate(resampling_rows, start=3):
        ws_resamp.cell(offset, 1, label)
        value_cell = ws_resamp.cell(offset, 2)
        if isinstance(value, str):
            _write_user_text(value_cell, value)
        else:
            value_cell.value = value

    workbook.save(path)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Register CLI options for ``manager-diagnostics peer-rank``."""
    parser.add_argument("--fund-dir", type=Path, required=True, help="folder with returns/peers")
    parser.add_argument("--out", type=Path, required=True, help="output folder for xlsx and json")
    parser.add_argument("--window", type=int, default=36, help="window length in months (36)")
    parser.add_argument("--as-of", default=None, help="as-of month YYYY-MM (default: last month)")
    parser.add_argument("--block", type=int, default=3, help="bootstrap block length in months (3)")
    parser.add_argument("--resamples", type=int, default=2000, help="bootstrap resamples (2000)")
    parser.add_argument("--seed", type=int, default=0, help="random seed for resampling (0)")


def run(args: argparse.Namespace) -> int:
    """Execute the peer rank diagnostic and return the process exit code."""
    fund_dir: Path = args.fund_dir
    out_dir: Path = args.out
    try:
        returns = read_monthly_csv(fund_dir / "returns.csv")
        peers = read_monthly_csv(fund_dir / "peers.csv")
        result = compute_peer_rank(returns, peers, window=args.window, as_of=args.as_of)
    except NotComputedError as exc:
        print(f"not computed: {exc}")
        return 2
    except (FileNotFoundError, InputError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        resampling = resample_peer_rank(
            result, block=args.block, resamples=args.resamples, seed=args.seed
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    payload = build_json_payload(result, resampling)
    try:
        publish_pair(
            out_dir,
            "peer-rank",
            lambda path: write_workbook(path, result, resampling),
            payload,
        )
    except OSError as error:
        print(f"not computed: cannot write the output files: {error}")
        return 2
    return 0
