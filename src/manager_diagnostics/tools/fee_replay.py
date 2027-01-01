"""Month-by-month management and incentive fees with hurdle, high-water mark and crystallisation."""

from __future__ import annotations

import json
import math
import re
from argparse import ArgumentParser, Namespace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from manager_diagnostics.inputs import InputError, read_monthly_csv
from manager_diagnostics.outputs import publish_pair

SUMMARY = (
    "Replays management and incentive fees month by month and compares up to two share classes."
)

TERMS_KEYS = (
    "name",
    "management_fee_rate",
    "performance_fee_rate",
    "hurdle_rate",
    "high_water_mark",
    "crystallisation_months",
)

_CLASS_NAME = re.compile(r"^[A-Za-z0-9 _-]{1,20}$")


class FeeReplayNotComputedError(Exception):
    """Raised when replay would divide by a non-positive net asset value."""

    def __init__(self, month_index: int, class_name: str | None = None) -> None:
        self.month_index = month_index
        self.class_name = class_name
        super().__init__(month_index, class_name)


def add_arguments(parser: ArgumentParser) -> None:
    parser.add_argument(
        "--fund-dir",
        type=Path,
        required=True,
        help="Folder holding returns.csv and terms.json",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Folder for fee-replay.xlsx and fee-replay.json",
    )


def _validate_class(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"classes[{index}] must be an object")
    missing = [key for key in TERMS_KEYS if key not in raw]
    if missing:
        raise ValueError(f"classes[{index}] is missing: {', '.join(missing)}")
    name = raw["name"]
    if not isinstance(name, str) or not name:
        raise ValueError(f"classes[{index}].name must be a non-empty string")
    if not _CLASS_NAME.fullmatch(name):
        raise InputError(
            f"class {name!r} name must be 1 to 20 characters and contain only "
            "letters, digits, spaces, hyphens, and underscores"
        )
    terms: dict[str, Any] = {"name": name}
    for key in (
        "management_fee_rate",
        "performance_fee_rate",
        "hurdle_rate",
    ):
        value = raw[key]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"classes[{index}].{key} must be a number")
        number = float(value)
        if not math.isfinite(number):
            raise InputError(f"class {name!r} {key} must be a finite number")
        if number < 0:
            raise ValueError(f"classes[{index}].{key} must not be negative")
        terms[key] = number
    if terms["performance_fee_rate"] >= 1:
        raise ValueError(f"classes[{index}].performance_fee_rate must be less than 1")
    hwm = raw["high_water_mark"]
    if not isinstance(hwm, bool):
        raise ValueError(f"classes[{index}].high_water_mark must be true or false")
    terms["high_water_mark"] = hwm
    cryst = raw["crystallisation_months"]
    if isinstance(cryst, bool) or not isinstance(cryst, (int, float)):
        raise ValueError(f"classes[{index}].crystallisation_months must be a positive whole number")
    cryst_number = float(cryst)
    if not math.isfinite(cryst_number):
        raise InputError(f"class {name!r} crystallisation_months must be a finite number")
    if cryst_number != int(cryst_number) or int(cryst_number) < 1:
        raise ValueError(f"classes[{index}].crystallisation_months must be a positive whole number")
    terms["crystallisation_months"] = int(cryst_number)
    return terms


def load_terms(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("terms.json must be an object")
    classes = data.get("classes")
    if not isinstance(classes, list) or not classes:
        raise ValueError("terms.json must contain a non-empty classes array")
    if len(classes) > 2:
        raise ValueError("terms.json must contain at most two classes")
    parsed = [_validate_class(item, index) for index, item in enumerate(classes)]
    seen: set[str] = set()
    for terms in parsed:
        key = terms["name"].casefold()
        if key == "summary":
            raise InputError(f"class {terms['name']!r} name is reserved for the summary sheet")
        if key in seen:
            raise InputError(f"class {terms['name']!r} name is duplicated")
        seen.add(key)
    return parsed


def replay_fees(gross: list[float], terms: dict[str, Any]) -> list[dict[str, float]]:
    """Apply fee rules 1–6; return one record per month."""
    management = float(terms["management_fee_rate"])
    performance = float(terms["performance_fee_rate"])
    hurdle = float(terms["hurdle_rate"])
    crystallisation = int(terms["crystallisation_months"])
    use_hwm = bool(terms["high_water_mark"])

    nav = 100.0
    high_water = 100.0
    months_since = 0
    previous_net = 100.0
    rows: list[dict[str, float]] = []

    for month_index, gross_return in enumerate(gross, start=1):
        opening = nav
        nav = opening * (1.0 + gross_return)
        management_fee = opening * management / 12.0
        nav -= management_fee

        months_since += 1
        mark = high_water * (1.0 + hurdle * months_since / 12.0)
        accrual = performance * max(nav - mark, 0.0)

        if month_index % crystallisation == 0:
            paid = accrual
            nav -= paid
            accrual = 0.0
            high_water = max(high_water, nav) if use_hwm else nav
            months_since = 0
        else:
            paid = 0.0

        net_nav = nav - accrual
        if net_nav <= 0 or nav <= 0:
            raise FeeReplayNotComputedError(month_index)
        net_return = net_nav / previous_net - 1.0
        previous_net = net_nav

        rows.append(
            {
                "gross_return": gross_return,
                "opening_nav": opening,
                "management_fee": management_fee,
                "mark": mark,
                "accrual": accrual,
                "paid": paid,
                "nav_after_fees": nav,
                "high_water_mark": high_water,
                "net_nav": net_nav,
                "net_return": net_return,
            }
        )
    return rows


def annualized_return(returns: list[float]) -> float:
    product = 1.0
    for value in returns:
        product *= 1.0 + value
    if not returns:
        return 0.0
    return float(product ** (12.0 / len(returns)) - 1.0)


def _round_half_up(value: float, places: int) -> float:
    """Round like Excel's ROUND (ties away from zero), not Python's ties-to-even."""
    quantum = Decimal(1).scaleb(-places)
    return float(Decimal(repr(value)).quantize(quantum, rounding=ROUND_HALF_UP))


def summarize_class(gross: list[float], rows: list[dict[str, float]]) -> dict[str, float]:
    total_management = sum(_round_half_up(row["management_fee"], 6) for row in rows)
    total_incentive = sum(row["paid"] for row in rows)
    ending_net = rows[-1]["net_nav"]
    ending_hwm = rows[-1]["high_water_mark"]
    gross_ann = annualized_return(gross)
    net_ann = annualized_return([row["net_return"] for row in rows])
    gain_to_hwm = max(ending_hwm / ending_net - 1.0, 0.0) if ending_net > 0 else 0.0
    return {
        "total_management_fee": total_management,
        "total_incentive_fee": total_incentive,
        "ending_net_nav": ending_net,
        "annualized_gross_return": gross_ann,
        "annualized_net_return": net_ann,
        "fee_drag": gross_ann - net_ann,
        "gain_to_high_water_mark": gain_to_hwm,
    }


def _terms_layout(sheet: Worksheet, terms: dict[str, Any]) -> dict[str, str]:
    sheet["A1"] = "management_fee_rate"
    sheet["B1"] = terms["management_fee_rate"]
    sheet["A2"] = "performance_fee_rate"
    sheet["B2"] = terms["performance_fee_rate"]
    sheet["A3"] = "hurdle_rate"
    sheet["B3"] = terms["hurdle_rate"]
    sheet["A4"] = "crystallisation_months"
    sheet["B4"] = terms["crystallisation_months"]
    sheet["A5"] = "high_water_mark"
    sheet["B5"] = 1 if terms["high_water_mark"] else 0
    return {
        "m": "$B$1",
        "p": "$B$2",
        "h": "$B$3",
        "c": "$B$4",
        "hwm": "$B$5",
    }


def _write_class_sheet(
    sheet: Worksheet,
    months: tuple[str, ...],
    terms: dict[str, Any],
) -> None:
    refs = _terms_layout(sheet, terms)
    headers = (
        "month",
        "gross_return",
        "opening_nav",
        "management_fee",
        "mark",
        "accrual",
        "paid",
        "nav_after_fees",
        "high_water_mark",
        "net_nav",
        "net_return",
        "months_since_crystallisation",
        "gross_growth",
        "net_growth",
    )
    for column, title in enumerate(headers, start=1):
        sheet.cell(row=6, column=column, value=title)

    sheet["H7"] = 100
    sheet["I7"] = 100
    sheet["J7"] = 100
    sheet["L7"] = 0

    for offset, label in enumerate(months):
        row = 8 + offset
        sheet.cell(row=row, column=1, value=label)
        sheet.cell(row=row, column=2, value=f"='summary'!E{2 + offset}")

        sheet.cell(row=row, column=3, value=f"=H{row - 1}")
        sheet.cell(row=row, column=4, value=f"=C{row}*{refs['m']}/12")
        grossed = f"C{row}*(1+B{row})"
        after_mgmt = f"({grossed}-D{row})"
        sheet.cell(row=row, column=12, value=f"=IF(MOD(ROW()-8,{refs['c']})=0,1,L{row - 1}+1)")
        sheet.cell(row=row, column=5, value=f"=I{row - 1}*(1+{refs['h']}*L{row}/12)")
        sheet.cell(
            row=row,
            column=6,
            value=f"=IF(MOD(ROW()-7,{refs['c']})=0,0,{refs['p']}*MAX({after_mgmt}-E{row},0))",
        )
        sheet.cell(
            row=row,
            column=7,
            value=f"=IF(MOD(ROW()-7,{refs['c']})=0,{refs['p']}*MAX({after_mgmt}-E{row},0),0)",
        )
        sheet.cell(row=row, column=8, value=f"={after_mgmt}-G{row}")
        sheet.cell(
            row=row,
            column=9,
            value=(
                f"=IF(MOD(ROW()-7,{refs['c']})=0,"
                f"IF({refs['hwm']}=1,MAX(I{row - 1},H{row}),H{row}),I{row - 1})"
            ),
        )
        sheet.cell(row=row, column=10, value=f"=H{row}-F{row}")
        sheet.cell(row=row, column=11, value=f"=J{row}/J{row - 1}-1")
        sheet.cell(row=row, column=13, value=f"=1+B{row}")
        sheet.cell(row=row, column=14, value=f"=1+K{row}")


def _summary_row(
    sheet: Worksheet,
    row: int,
    label: str,
    class_sheet: str,
    first_data_row: int,
    last_data_row: int,
) -> None:
    sheet.cell(row=row, column=1, value=label)
    n_months = last_data_row - first_data_row + 1
    if label == "total_management_fee":
        sheet.cell(
            row=row,
            column=2,
            value=(f"=SUMPRODUCT(ROUND('{class_sheet}'!" f"D{first_data_row}:D{last_data_row},6))"),
        )
    elif label == "total_incentive_fee":
        sheet.cell(
            row=row, column=2, value=f"=SUM('{class_sheet}'!G{first_data_row}:G{last_data_row})"
        )
    elif label == "ending_net_nav":
        sheet.cell(row=row, column=2, value=f"='{class_sheet}'!J{last_data_row}")
    elif label == "annualized_gross_return":
        sheet.cell(
            row=row,
            column=2,
            value=(
                f"=((PRODUCT('{class_sheet}'!M{first_data_row}:M{last_data_row}))^(12/{n_months}))-1"
            ),
        )
    elif label == "annualized_net_return":
        sheet.cell(
            row=row,
            column=2,
            value=(
                f"=((PRODUCT('{class_sheet}'!N{first_data_row}:N{last_data_row}))^(12/{n_months}))-1"
            ),
        )
    elif label == "fee_drag":
        sheet.cell(row=row, column=2, value=f"=B{row - 2}-B{row - 1}")
    elif label == "gain_to_high_water_mark":
        sheet.cell(
            row=row,
            column=2,
            value=f"=MAX('{class_sheet}'!I{last_data_row}/'{class_sheet}'!J{last_data_row}-1,0)",
        )


def write_workbook(
    path: Path,
    months: tuple[str, ...],
    gross: list[float],
    classes: list[dict[str, Any]],
) -> None:
    book = Workbook()
    assert book.active is not None
    book.remove(book.active)
    first_data_row = 8
    last_data_row = 7 + len(months)
    sheet_names: list[str] = []

    for terms in classes:
        name = str(terms["name"])
        sheet = book.create_sheet(title=name)
        _write_class_sheet(sheet, months, terms)
        sheet_names.append(name)

    summary = book.create_sheet(title="summary")
    summary["D1"] = "Month"
    summary["E1"] = "Shared gross return"
    summary.column_dimensions["D"].width = 12
    summary.column_dimensions["E"].width = 22
    for row, (month, gross_return) in enumerate(zip(months, gross, strict=True), start=2):
        summary.cell(row=row, column=4, value=month)
        summary.cell(row=row, column=5, value=gross_return)

    summary_labels = (
        "total_management_fee",
        "total_incentive_fee",
        "ending_net_nav",
        "annualized_gross_return",
        "annualized_net_return",
        "fee_drag",
        "gain_to_high_water_mark",
    )
    row = 1
    class_starts: list[int] = []
    for terms, sheet_name in zip(classes, sheet_names, strict=True):
        summary.cell(row=row, column=1, value=f"class_{terms['name']}")
        row += 1
        class_starts.append(row)
        for label in summary_labels:
            _summary_row(summary, row, label, sheet_name, first_data_row, last_data_row)
            row += 1
    if len(class_starts) == 2:
        summary.cell(row=row, column=1, value="class_B_minus_A")
        row += 1
        a_start, b_start = class_starts
        for offset, label in enumerate(summary_labels):
            summary.cell(row=row + offset, column=1, value=label)
            summary.cell(
                row=row + offset, column=2, value=f"=B{b_start + offset}-B{a_start + offset}"
            )
        row += len(summary_labels)

    book.save(path)


def build_output(
    months: tuple[str, ...],
    gross: list[float],
    classes: list[dict[str, Any]],
) -> dict[str, Any]:
    class_outputs: list[dict[str, Any]] = []
    summary_rows: list[dict[str, float]] = []
    for terms in classes:
        try:
            monthly = replay_fees(gross, terms)
        except FeeReplayNotComputedError as error:
            raise FeeReplayNotComputedError(error.month_index, str(terms["name"])) from error
        summary = summarize_class(gross, monthly)
        class_outputs.append(
            {
                "name": terms["name"],
                "terms": {key: terms[key] for key in TERMS_KEYS},
                "monthly": [
                    {"month": month, **row} for month, row in zip(months, monthly, strict=True)
                ],
                "summary": summary,
            }
        )
        summary_rows.append(summary)

    payload: dict[str, Any] = {
        "first_month": months[0],
        "last_month": months[-1],
        "months": list(months),
        "classes": class_outputs,
    }
    if len(summary_rows) == 2:
        payload["class_b_minus_a"] = {
            key: summary_rows[1][key] - summary_rows[0][key] for key in summary_rows[0]
        }
    return payload


def run(args: Namespace) -> int:
    fund_dir: Path = args.fund_dir
    out_dir: Path = args.out
    returns_path = fund_dir / "returns.csv"
    terms_path = fund_dir / "terms.json"

    try:
        table = read_monthly_csv(returns_path)
    except (InputError, FileNotFoundError) as error:
        print(f"not computed: {error}")
        return 2

    if "gross_return" not in table.columns:
        print("not computed: returns.csv has no gross_return column")
        return 2

    gross_column = table.column("gross_return")
    if any(value is None for value in gross_column):
        print("not computed: gross_return has an empty cell")
        return 2

    gross = [float(value) for value in gross_column if value is not None]
    months = table.months

    try:
        classes = load_terms(terms_path)
    except (OSError, json.JSONDecodeError, ValueError, InputError) as error:
        print(f"not computed: {error}")
        return 2

    try:
        payload = build_output(months, gross, classes)
    except FeeReplayNotComputedError as error:
        label = months[error.month_index - 1]
        class_name = error.class_name or "?"
        print(
            "not computed: net asset value after fees is not positive for month "
            f"{label!r} (class {class_name!r})"
        )
        return 2

    for class_payload in payload["classes"]:
        for month_row in class_payload["monthly"]:
            if month_row["net_nav"] <= 0:
                print(
                    "not computed: net asset value after fees is not positive for month "
                    f"{month_row['month']!r} (class {class_payload['name']!r})"
                )
                return 2

    try:
        publish_pair(
            out_dir,
            "fee-replay",
            lambda path: write_workbook(path, months, gross, classes),
            payload,
        )
    except OSError as error:
        print(f"not computed: cannot write the output files: {error}")
        return 2
    return 0
