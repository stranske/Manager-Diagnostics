"""The workbook rule from docs/DESIGN.md: formulas that need no array evaluation.

Excel without dynamic arrays returns #VALUE! for a formula that applies an operator to a
multi-cell range, for example ``=PRODUCT(1+B8:B43)``. The library the tests use to recalculate a
workbook evaluates such a formula, so the agreement tests cannot see the problem. This check can.
"""

from __future__ import annotations

import re
from pathlib import Path

import openpyxl

_CELL = r"\$?[A-Z]{1,3}\$?[0-9]+"
_RANGE = rf"(?:'[^']+'!|[A-Za-z0-9_]+!)?{_CELL}:{_CELL}"
_OPERATOR = r"[-+*/^<>=&]"
_RANGE_WITH_OPERATOR = re.compile(rf"{_OPERATOR}\s*{_RANGE}|{_RANGE}\s*{_OPERATOR}")
_SUMPRODUCT = re.compile(r"SUMPRODUCT\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)")


def needs_array_evaluation(formula: str) -> bool:
    """True when the formula applies an operator to a multi-cell range outside SUMPRODUCT."""
    body = formula[1:] if formula.startswith("=") else formula
    body = _SUMPRODUCT.sub("0", body)
    return _RANGE_WITH_OPERATOR.search(body) is not None


def array_formulas(path: Path) -> list[str]:
    """Every formula in the workbook that needs array evaluation, as ``sheet!cell: formula``."""
    found: list[str] = []
    workbook = openpyxl.load_workbook(path)
    for sheet in workbook:
        for row in sheet.iter_rows():
            for cell in row:
                value = cell.value
                if (
                    isinstance(value, str)
                    and value.startswith("=")
                    and needs_array_evaluation(value)
                ):
                    found.append(f"{sheet.title}!{cell.coordinate}: {value}")
    return found
