"""Monitoring-rule calibrator: false-alarm rate and detection delay for trailing-return rules."""

from __future__ import annotations

import json
import math
import re
from argparse import ArgumentParser, Namespace
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from openpyxl import Workbook

from manager_diagnostics.outputs import publish_pair

SUMMARY = (
    "Calibrates trailing active-return monitoring rules: expected firing rate and detection delay."
)

_NAME_PATTERN = re.compile(r"^[A-Za-z0-9 _-]+$")
# The statistic is written to the workbook as a label, so it is validated like a name.
# Allow spaces, letters, digits, hyphens, and underscores, up to 40 characters.
_STATISTIC_PATTERN = re.compile(r"^[A-Za-z0-9 _-]{1,40}$")
_MAX_RULES = 20
_MAX_CHANGED = 5
_MIN_WINDOW = 2
_MAX_EXCEL_FORMULA_CHARS = 8192
_MIN_HORIZON = 12
_MIN_PATHS = 1000


class ConfigError(ValueError):
    """Raised when ``rules.json`` fails validation."""


class NotComputedError(ValueError):
    """Raised when no monitoring rule can be evaluated."""


def add_arguments(parser: ArgumentParser) -> None:
    """Register CLI options for ``manager-diagnostics rule-calibrator``."""
    parser.add_argument(
        "--fund-dir",
        type=Path,
        required=True,
        help="Folder holding rules.json",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Folder for rule-calibrator.xlsx and rule-calibrator.json",
    )


def variance_factor(window: int, rho: float) -> float:
    """Variance inflation factor for the sample mean of ``window`` AR(1) months."""
    if window < 1:
        raise ValueError(f"window must be at least 1 (got {window})")
    if not (-1.0 < rho < 1.0):
        raise ValueError(f"rho must be strictly between -1 and 1 (got {rho})")
    if rho == 0.0:
        return 1.0
    if window == 1:
        return 1.0
    # For rho < 0, use the closed form to avoid catastrophic cancellation in the
    # alternating sum. For rho >= 0, use the direct sum (numerically stable).
    if rho < 0.0:
        one_minus_rho = 1.0 - rho
        one_minus_rho_sq = one_minus_rho * one_minus_rho
        rho_power_window = rho**window
        one_minus_rho_power_window = 1.0 - rho_power_window
        numerator = window * one_minus_rho - one_minus_rho_power_window
        result = 1.0 + 2.0 * rho * numerator / (window * one_minus_rho_sq)
    else:
        # For rho >= 0, use direct sum to avoid catastrophic cancellation when rho is close to 1.
        # variance_factor = 1 + 2 * sum_{k=1}^{window-1} (window - k) * rho^k / window
        # This is numerically stable because we're adding positive terms.
        total = 0.0
        rho_power = rho
        for k in range(1, window):
            total += float(window - k) * rho_power
            rho_power *= rho
        result = 1.0 + 2.0 * total / float(window)
    if result <= 0.0:
        raise ValueError(f"variance_factor nonpositive for window={window}, rho={rho}")
    return result


def check_probability(
    active_return: float,
    tracking_error: float,
    rho: float,
    window: int,
    threshold: float,
) -> float:
    """Steady-state probability that 12 * trailing ``window``-month mean is below ``threshold``."""
    if tracking_error <= 0.0:
        raise ValueError(f"tracking_error must be above 0 (got {tracking_error})")
    mu = active_return / 12.0
    sigma = tracking_error / math.sqrt(12.0)
    vf = variance_factor(window, rho)
    z = (threshold / 12.0 - mu) / (sigma * math.sqrt(vf / window))
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def trailing_mean_flags(
    active: Sequence[float],
    window: int,
    threshold: float,
) -> list[bool]:
    """Return whether 12 * trailing ``window``-month mean is strictly below ``threshold``."""
    if window < 1:
        raise ValueError(f"window must be at least 1 (got {window})")
    if len(active) < window:
        raise ValueError(f"active length ({len(active)}) must be at least window ({window})")
    return [
        12.0 * (sum(active[idx : idx + window]) / window) < threshold
        for idx in range(len(active) - window + 1)
    ]


def count_alarms(flags: Sequence[bool]) -> int:
    """Count new alarms starting in months 1..H, where ``flags[0]`` is month 0."""
    return sum(1 for idx in range(1, len(flags)) if flags[idx] and not flags[idx - 1])


def first_firing(flags: Sequence[bool]) -> int | None:
    """Return the first month in 1..H where ``flags`` is True (``flags[0]`` is month 0)."""
    for month in range(1, len(flags)):
        if flags[month]:
            return month
    return None


def censored_quantile(times: Sequence[int | None], q: float) -> int | None:
    """Return the ``ceil(q * n)``-th smallest time, treating ``None`` as censored (largest)."""
    if not (0.0 < q <= 1.0):
        raise ValueError(f"q must be in (0, 1] (got {q})")
    n = len(times)
    if n == 0:
        return None
    rank = math.ceil(q * n)
    observed = sorted(value for value in times if value is not None)
    if rank > len(observed):
        return None
    return observed[rank - 1]


def _require_finite(raw: Any, field: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(f"{field} must be a finite number")
    value = float(raw)
    if not math.isfinite(value):
        raise ConfigError(f"{field} must be a finite number")
    return value


def _require_whole(raw: Any, field: str, minimum: int) -> int:
    message = f"{field} must be a whole number of {minimum} or more"
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(message)
    if isinstance(raw, float) and (not math.isfinite(raw) or not raw.is_integer()):
        raise ConfigError(message)
    # A JSON integer stays a Python int, so a 64-bit seed is used and recorded exactly.
    value = int(raw)
    if value < minimum:
        raise ConfigError(message)
    return value


def _validate_name(raw: Any, field: str, seen: set[str]) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(f"{field} must be a non-empty string")
    if not _NAME_PATTERN.fullmatch(raw):
        raise ConfigError(
            f"{field} {raw!r} may contain only letters, digits, spaces, hyphens and underscores"
        )
    folded = raw.casefold()
    if folded == "expected":
        raise ConfigError(f"{field} must not equal 'expected'")
    if folded in seen:
        raise ConfigError(f"{field} {raw!r} is duplicated (ignoring case)")
    seen.add(folded)
    return raw


def validate_config(raw: Any) -> dict[str, Any]:
    """Validate and normalise a parsed ``rules.json`` object."""
    if not isinstance(raw, dict):
        raise ConfigError("rules.json must be a JSON object")

    expected_raw = raw.get("expected")
    if not isinstance(expected_raw, dict):
        raise ConfigError("expected must be an object")
    if "active_return" not in expected_raw:
        raise ConfigError("expected.active_return is required")
    if "tracking_error" not in expected_raw:
        raise ConfigError("expected.tracking_error is required")

    exp_active = _require_finite(expected_raw["active_return"], "expected.active_return")
    tracking_error = _require_finite(expected_raw["tracking_error"], "expected.tracking_error")
    if tracking_error <= 0.0:
        raise ConfigError("expected.tracking_error must be above 0")

    rho_raw = expected_raw.get("autocorrelation", 0.0)
    rho = _require_finite(rho_raw, "expected.autocorrelation")
    if not (-1.0 < rho < 1.0):
        raise ConfigError("expected.autocorrelation must be strictly between -1 and 1")

    changed_raw = raw.get("changed", [])
    if not isinstance(changed_raw, list):
        raise ConfigError("changed must be an array")
    if len(changed_raw) > _MAX_CHANGED:
        raise ConfigError(f"changed must contain at most {_MAX_CHANGED} scenarios")
    seen_scenarios: set[str] = set()
    changed: list[dict[str, Any]] = []
    for idx, item in enumerate(changed_raw):
        if not isinstance(item, dict):
            raise ConfigError(f"changed[{idx}] must be an object")
        name = _validate_name(item.get("name"), f"changed[{idx}].name", seen_scenarios)
        if "active_return" not in item:
            raise ConfigError(f"changed[{idx}].active_return is required")
        active_return = _require_finite(item["active_return"], f"changed[{idx}].active_return")
        changed.append({"name": name, "active_return": active_return})

    rules_raw = raw.get("rules")
    if not isinstance(rules_raw, list) or not rules_raw:
        raise ConfigError("rules must be a non-empty array")
    if len(rules_raw) > _MAX_RULES:
        raise ConfigError(f"rules must contain at most {_MAX_RULES} entries")
    seen_rules: set[str] = set()
    rules: list[dict[str, Any]] = []
    for idx, item in enumerate(rules_raw):
        if not isinstance(item, dict):
            raise ConfigError(f"rules[{idx}] must be an object")
        name = _validate_name(item.get("name"), f"rules[{idx}].name", seen_rules)
        statistic = item.get("statistic")
        if not isinstance(statistic, str) or not _STATISTIC_PATTERN.fullmatch(statistic):
            raise ConfigError(
                f"rules[{idx}].statistic must be 1 to 40 letters, digits, spaces, hyphens or underscores"
            )
        entry: dict[str, Any] = {"name": name, "statistic": statistic}
        if statistic == "mean" or "window_months" in item:
            if "window_months" not in item:
                raise ConfigError(f"rules[{idx}].window_months is required")
            entry["window_months"] = _require_whole(
                item["window_months"], f"rules[{idx}].window_months", _MIN_WINDOW
            )
        if statistic == "mean" or "threshold" in item:
            if "threshold" not in item:
                raise ConfigError(f"rules[{idx}].threshold is required")
            entry["threshold"] = _require_finite(item["threshold"], f"rules[{idx}].threshold")
        rules.append(entry)

    if "horizon_months" not in raw:
        raise ConfigError("horizon_months is required")
    horizon = _require_whole(raw["horizon_months"], "horizon_months", _MIN_HORIZON)
    if "paths" not in raw:
        raise ConfigError("paths is required")
    paths = _require_whole(raw["paths"], "paths", _MIN_PATHS)
    if "seed" not in raw:
        raise ConfigError("seed is required")
    seed = _require_whole(raw["seed"], "seed", 0)

    return {
        "expected": {
            "active_return": exp_active,
            "tracking_error": tracking_error,
            "autocorrelation": rho,
        },
        "changed": changed,
        "rules": rules,
        "horizon_months": horizon,
        "paths": paths,
        "seed": seed,
    }


def load_config(path: Path) -> dict[str, Any]:
    """Read and validate ``rules.json`` from ``path``."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return validate_config(data)


def _simulate_deviations(
    paths: int,
    total_months: int,
    monthly_std: float,
    rho: float,
    seed: int,
) -> np.ndarray:
    """Draw stationary AR(1) monthly deviations under rule 2."""
    rng = np.random.default_rng(seed)
    deviations = np.empty((paths, total_months), dtype=np.float64)
    deviations[:, 0] = rng.normal(0.0, monthly_std, size=paths)
    innov_std = monthly_std * math.sqrt(1.0 - rho * rho)
    innovations = rng.standard_normal(size=(paths, total_months - 1)) * innov_std
    if rho == 0.0:
        deviations[:, 1:] = innovations
    else:
        for month in range(1, total_months):
            deviations[:, month] = rho * deviations[:, month - 1] + innovations[:, month - 1]
    return deviations


def _censored_quantile_sorted(sorted_observed: np.ndarray, n_kept: int, q: float) -> int | None:
    if n_kept == 0:
        return None
    rank = math.ceil(q * n_kept)
    if rank > int(sorted_observed.size):
        return None
    return int(sorted_observed[rank - 1])


def simulate(config: dict[str, Any]) -> dict[str, Any]:
    """Evaluate all supported rules under closed form and rules 1 to 7 simulation."""
    cfg = validate_config(config)
    expected = cfg["expected"]
    exp_active = float(expected["active_return"])
    tracking_error = float(expected["tracking_error"])
    rho = float(expected["autocorrelation"])
    horizon = int(cfg["horizon_months"])
    paths = int(cfg["paths"])
    seed = int(cfg["seed"])

    evaluated_rules: list[dict[str, Any]] = []
    not_evaluated: list[dict[str, str]] = []
    for rule in cfg["rules"]:
        if rule["statistic"] == "mean":
            evaluated_rules.append(rule)
        else:
            not_evaluated.append(
                {
                    "rule": str(rule["name"]),
                    "reason": (
                        f"statistic {rule['statistic']!r} is not supported; "
                        "only 'mean' is evaluated"
                    ),
                }
            )

    # If there are no evaluated rules, raise NotComputedError
    if not evaluated_rules:
        reasons = "; ".join(f"{item['rule']} ({item['reason']})" for item in not_evaluated)
        raise NotComputedError(f"no rule can be evaluated: {reasons}")

    burn_in = max(int(rule["window_months"]) for rule in evaluated_rules)
    total_months = burn_in + horizon
    monthly_std = tracking_error / math.sqrt(12.0)
    deviations = _simulate_deviations(paths, total_months, monthly_std, rho, seed)

    scenarios: list[tuple[str, float]] = [("expected", exp_active)]
    scenarios.extend((str(item["name"]), float(item["active_return"])) for item in cfg["changed"])

    exp_mu = exp_active / 12.0
    scenario_active: list[tuple[str, float, np.ndarray]] = []
    for scenario_name, active_return in scenarios:
        mean_path = np.empty(total_months, dtype=np.float64)
        mean_path[:burn_in] = exp_mu
        mean_path[burn_in:] = active_return / 12.0
        scenario_active.append((scenario_name, active_return, deviations + mean_path[None, :]))

    results: list[dict[str, Any]] = []
    for rule in evaluated_rules:
        rule_name = str(rule["name"])
        window = int(rule["window_months"])
        threshold = float(rule["threshold"])
        start = burn_in - window

        for scenario_name, active_return, active in scenario_active:
            prob = check_probability(active_return, tracking_error, rho, window, threshold)
            fired_months = 120.0 * prob

            sub = active[:, start:total_months]
            cumsum = np.empty((paths, window + horizon + 1), dtype=np.float64)
            cumsum[:, 0] = 0.0
            np.cumsum(sub, axis=1, out=cumsum[:, 1:])
            means = (cumsum[:, window:] - cumsum[:, :-window]) / float(window)
            flags = (12.0 * means) < threshold

            already_fired = flags[:, 0]
            already_fired_share = float(np.mean(already_fired))
            alarm_counts = np.sum(flags[:, 1:] & ~flags[:, :-1], axis=1)
            alarms_per_ten_years = float(np.mean(alarm_counts) * (120.0 / horizon))

            kept = flags[~already_fired, 1:]
            paths_from_clear = int(kept.shape[0])
            if paths_from_clear == 0:
                fires_within: float | None = None
                censored_share: float | None = None
                median_months: int | None = None
                p90_months: int | None = None
            else:
                fired_any = np.any(kept, axis=1)
                fires_within = float(np.mean(fired_any))
                censored_share = 1.0 - fires_within
                first_months = np.argmax(kept[fired_any], axis=1) + 1
                sorted_first = np.sort(first_months)
                median_months = _censored_quantile_sorted(sorted_first, paths_from_clear, 0.5)
                p90_months = _censored_quantile_sorted(sorted_first, paths_from_clear, 0.9)

            results.append(
                {
                    "rule": rule_name,
                    "scenario": scenario_name,
                    "check_probability": prob,
                    "fired_months_per_ten_years": fired_months,
                    "alarms_per_ten_years": alarms_per_ten_years,
                    "already_fired_share": already_fired_share,
                    "paths_from_clear": paths_from_clear,
                    "fires_within_horizon": fires_within,
                    "censored_share": censored_share,
                    "median_months_to_fire": median_months,
                    "p90_months_to_fire": p90_months,
                }
            )

    return {
        "seed": seed,
        "paths": paths,
        "horizon_months": horizon,
        "expected": dict(expected),
        "not_evaluated": not_evaluated,
        "results": results,
    }


def _months_label(record: dict[str, Any], key: str, censored_label: str) -> int | str:
    """Months to fire for the workbook: the number, the censored text, or why there is none."""
    if record["paths_from_clear"] == 0:
        return "not computed: no clear paths"
    value = record[key]
    return censored_label if value is None else int(value)


def write_workbook(path: Path, config: dict[str, Any], payload: dict[str, Any]) -> None:
    """Write ``rule-calibrator.xlsx`` with ``inputs``, ``summary``, and ``simulation`` sheets."""
    book = Workbook()
    ws_in = book.active
    assert ws_in is not None
    ws_in.title = "inputs"

    expected = config["expected"]
    ws_in["A1"] = "parameter"
    ws_in["B1"] = "value"
    ws_in["A2"] = "expected_active_return"
    ws_in["B2"] = expected["active_return"]
    ws_in["A3"] = "tracking_error"
    ws_in["B3"] = expected["tracking_error"]
    ws_in["A4"] = "autocorrelation"
    ws_in["B4"] = expected["autocorrelation"]
    ws_in["A5"] = "horizon_months"
    ws_in["B5"] = config["horizon_months"]

    ws_in["A7"] = "scenario"
    ws_in["B7"] = "active_return"
    scenario_rows: dict[str, int] = {"expected": 8}
    ws_in["A8"] = "expected"
    ws_in["B8"] = "=B2"
    row = 9
    for scenario in config["changed"]:
        ws_in.cell(row=row, column=1, value=scenario["name"])
        ws_in.cell(row=row, column=2, value=scenario["active_return"])
        scenario_rows[str(scenario["name"])] = row
        row += 1

    row += 1
    ws_in.cell(row=row, column=1, value="rule")
    ws_in.cell(row=row, column=2, value="statistic")
    ws_in.cell(row=row, column=3, value="window_months")
    ws_in.cell(row=row, column=4, value="threshold")
    row += 1
    rule_rows: dict[str, int] = {}
    rule_windows: dict[str, int] = {}
    for rule in config["rules"]:
        ws_in.cell(row=row, column=1, value=rule["name"])
        ws_in.cell(row=row, column=2, value=rule["statistic"])
        if "window_months" in rule:
            ws_in.cell(row=row, column=3, value=rule["window_months"])
            rule_windows[str(rule["name"])] = int(rule["window_months"])
        if "threshold" in rule:
            ws_in.cell(row=row, column=4, value=rule["threshold"])
        rule_rows[str(rule["name"])] = row
        row += 1

    ws_summary = book.create_sheet(title="summary")
    summary_headers = (
        "rule",
        "scenario",
        "window_months",
        "threshold",
        "monthly_mean",
        "monthly_std",
        "vf",
        "z",
        "check_probability",
        "fired_months_per_ten_years",
    )
    for col, header in enumerate(summary_headers, start=1):
        ws_summary.cell(row=1, column=col, value=header)

    s_row = 2
    for record in payload["results"]:
        r_idx = rule_rows[record["rule"]]
        sc_idx = scenario_rows[record["scenario"]]
        ws_summary.cell(row=s_row, column=1, value=record["rule"])
        ws_summary.cell(row=s_row, column=2, value=record["scenario"])
        ws_summary.cell(row=s_row, column=3, value=f"=inputs!C{r_idx}")
        ws_summary.cell(row=s_row, column=4, value=f"=inputs!D{r_idx}")
        ws_summary.cell(row=s_row, column=5, value=f"=inputs!B{sc_idx}/12")
        ws_summary.cell(row=s_row, column=6, value="=inputs!$B$3/SQRT(12)")
        # Mirror variance_factor: closed form for negative rho, direct sum otherwise.
        # The direct sum is expanded for this row's window and used only while the
        # live window still equals it; an edited window falls back to the closed form.
        rho_ref = "inputs!$B$4"
        closed_form = (
            f"1+2*{rho_ref}*(C{s_row}*(1-{rho_ref})-(1-{rho_ref}^C{s_row}))/"
            f"(C{s_row}*(1-{rho_ref})^2)"
        )
        window = rule_windows[record["rule"]]
        terms = "+".join(f"{window - k}*{rho_ref}^{k}" for k in range(1, window))
        direct_sum = f"1+2/{window}*({terms})"
        vf_formula = (
            f"=IF({rho_ref}=0,1,IF(C{s_row}=1,1,IF(C{s_row}=2,1+{rho_ref},"
            f"IF(OR({rho_ref}<0,C{s_row}<>{window}),{closed_form},{direct_sum}))))"
        )
        if window <= 2 or len(vf_formula) > _MAX_EXCEL_FORMULA_CHARS:
            vf_formula = (
                f"=IF({rho_ref}=0,1,IF(C{s_row}=1,1,IF(C{s_row}=2,1+{rho_ref},{closed_form})))"
            )
        ws_summary.cell(row=s_row, column=7, value=vf_formula)
        ws_summary.cell(
            row=s_row,
            column=8,
            value=f"=(D{s_row}/12-E{s_row})/(F{s_row}*SQRT(G{s_row}/C{s_row}))",
        )
        ws_summary.cell(row=s_row, column=9, value=f"=NORMSDIST(H{s_row})")
        ws_summary.cell(row=s_row, column=10, value=f"=120*I{s_row}")
        s_row += 1

    for skipped in payload["not_evaluated"]:
        ws_summary.cell(row=s_row, column=1, value=skipped["rule"])
        ws_summary.cell(row=s_row, column=2, value=f"not evaluated: {skipped['reason']}")
        s_row += 1

    ws_sim = book.create_sheet(title="simulation")
    horizon = int(payload["horizon_months"])
    censored_label = f"more than {horizon} months"
    ws_sim["A1"] = "Python calculation: not a formula"
    ws_sim["A2"] = "seed"
    # Write seed as a string to preserve exact integer value (Excel cannot represent
    # large integers like 9007199254740993 exactly as floating-point)
    ws_sim["B2"] = str(payload["seed"])
    ws_sim["A3"] = "paths"
    ws_sim["B3"] = payload["paths"]
    ws_sim["A4"] = "horizon_months"
    ws_sim["B4"] = horizon

    sim_headers = (
        "rule",
        "scenario",
        "alarms_per_ten_years",
        "already_fired_share",
        "paths_from_clear",
        "fires_within_horizon",
        "censored_share",
        "median_months_to_fire",
        "p90_months_to_fire",
    )
    for col, header in enumerate(sim_headers, start=1):
        ws_sim.cell(row=6, column=col, value=header)

    for offset, record in enumerate(payload["results"], start=7):
        ws_sim.cell(row=offset, column=1, value=record["rule"])
        ws_sim.cell(row=offset, column=2, value=record["scenario"])
        ws_sim.cell(row=offset, column=3, value=record["alarms_per_ten_years"])
        ws_sim.cell(row=offset, column=4, value=record["already_fired_share"])
        ws_sim.cell(row=offset, column=5, value=record["paths_from_clear"])
        ws_sim.cell(
            row=offset,
            column=6,
            value=(
                "not computed: no clear paths"
                if record["fires_within_horizon"] is None
                else record["fires_within_horizon"]
            ),
        )
        ws_sim.cell(
            row=offset,
            column=7,
            value=(
                "not computed: no clear paths"
                if record["censored_share"] is None
                else record["censored_share"]
            ),
        )
        ws_sim.cell(
            row=offset,
            column=8,
            value=(_months_label(record, "median_months_to_fire", censored_label)),
        )
        ws_sim.cell(
            row=offset,
            column=9,
            value=(_months_label(record, "p90_months_to_fire", censored_label)),
        )

    book.save(path)


def run(args: Namespace) -> int:
    """Run the monitoring-rule calibrator and return the process exit code."""
    fund_dir: Path = args.fund_dir
    out_dir: Path = args.out
    rules_path = fund_dir / "rules.json"

    try:
        config = load_config(rules_path)
        payload = simulate(config)
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ConfigError,
        NotComputedError,
    ) as exc:
        print(f"not computed: {exc}")
        return 2

    try:
        publish_pair(
            out_dir,
            "rule-calibrator",
            lambda path: write_workbook(path, config, payload),
            payload,
        )
    except OSError as error:
        print(f"not computed: cannot write the output files: {error}")
        return 2
    return 0
