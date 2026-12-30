"""Shared reader for the monthly CSV files every diagnostic takes.

File format (docs/DESIGN.md, "Input files"): a header row, a ``month`` column holding
``YYYY-MM``, and one or more numeric columns. Returns are decimals, so two percent is ``0.02``.
An empty cell means "no return reported for that month" and is read as ``None``.
"""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

MONTH = re.compile(r"(\d{4})-(0[1-9]|1[0-2])")

# A monthly return above this size is far more likely to be a percentage typed as a number
# (2.0 meaning two percent) than a real 150 percent month, so the reader refuses it.
MAX_ABS_MONTHLY_RETURN = 1.5


class InputError(ValueError):
    """A monthly CSV file breaks the documented format. The message names the file and row."""


@dataclass(frozen=True)
class MonthlyTable:
    """Monthly values by column, in month order.

    ``months`` holds ``YYYY-MM`` labels, consecutive with no gaps. ``columns`` maps each
    column name to one value per month, ``None`` where the cell was empty.
    """

    months: tuple[str, ...]
    columns: dict[str, tuple[float | None, ...]]

    def column(self, name: str) -> tuple[float | None, ...]:
        """Return one column, or raise ``InputError`` naming the columns that exist."""
        if name not in self.columns:
            available = ", ".join(self.columns) or "none"
            raise InputError(f"no column {name!r}; columns present: {available}")
        return self.columns[name]


def month_index(label: str) -> int:
    """Return a month label as a count of months, so consecutive months differ by one."""
    match = MONTH.fullmatch(label)
    if match is None:
        raise InputError(f"month {label!r} is not in YYYY-MM form")
    return int(match.group(1)) * 12 + int(match.group(2)) - 1


def _reject_truncated_quoted_field(text: str, file_name: str) -> None:
    """Refuse CSV text that ends before a closing quote (truncated export)."""
    in_quotes = False
    index = 0
    while index < len(text):
        character = text[index]
        if in_quotes:
            if character == '"':
                if index + 1 < len(text) and text[index + 1] == '"':
                    index += 2
                    continue
                in_quotes = False
            index += 1
        elif character == '"':
            in_quotes = True
            index += 1
        else:
            index += 1
    if in_quotes:
        row = len(text.splitlines())
        raise InputError(f"{file_name} row {row}: quoted field is not closed")


def read_monthly_csv(path: Path, *, returns: bool = True) -> MonthlyTable:
    """Read a monthly CSV file into a ``MonthlyTable``.

    The months must be consecutive and increasing. With ``returns=True`` (the default) any
    value larger than ``MAX_ABS_MONTHLY_RETURN`` in size is refused as a percentage typed
    where a decimal belongs. Pass ``returns=False`` for files that hold levels, not returns.
    """
    text = path.read_text(encoding="utf-8-sig")
    _reject_truncated_quoted_field(text, path.name)
    rows = list(csv.reader(StringIO(text)))
    if not rows:
        raise InputError(f"{path.name}: the file is empty")
    header = [cell.strip() for cell in rows[0]]
    if not header or header[0] != "month":
        raise InputError(f"{path.name}: the first column must be named 'month'")
    names = header[1:]
    if not names:
        raise InputError(f"{path.name}: there is no value column after 'month'")
    if len(set(names)) != len(names):
        raise InputError(f"{path.name}: two columns share a name")

    months: list[str] = []
    values: dict[str, list[float | None]] = {name: [] for name in names}
    previous: int | None = None
    for number, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue
        label = row[0].strip()
        try:
            index = month_index(label)
        except InputError as error:
            raise InputError(f"{path.name} row {number}: {error}") from error
        if previous is not None and index != previous + 1:
            raise InputError(
                f"{path.name} row {number}: month {label} does not follow the month before it"
            )
        previous = index
        months.append(label)
        if len(row) - 1 > len(names):
            raise InputError(
                f"{path.name} row {number}: {len(row) - 1} values for {len(names)} columns"
            )
        cells = row[1:] + [""] * (len(names) - len(row[1:]))
        for name, cell in zip(names, cells, strict=True):
            values[name].append(_parse_cell(cell, path.name, number, name, returns))
    if not months:
        raise InputError(f"{path.name}: there are no data rows")
    return MonthlyTable(tuple(months), {name: tuple(column) for name, column in values.items()})


def _parse_cell(cell: str, file_name: str, row: int, column: str, returns: bool) -> float | None:
    text = cell.strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError as error:
        raise InputError(
            f"{file_name} row {row}: {column} value {text!r} is not a number"
        ) from error
    if not math.isfinite(value):
        raise InputError(f"{file_name} row {row}: {column} value {text!r} is not a finite number")
    if returns and abs(value) > MAX_ABS_MONTHLY_RETURN:
        raise InputError(
            f"{file_name} row {row}: {column} value {text} looks like a percentage; "
            "returns are decimals, so two percent is 0.02"
        )
    return value
