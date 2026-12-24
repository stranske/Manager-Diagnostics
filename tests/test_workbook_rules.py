"""The checker for the workbook rule must itself tell the two kinds of formula apart."""

from __future__ import annotations

import pytest

from tests.workbook_rules import needs_array_evaluation


@pytest.mark.parametrize(
    "formula",
    [
        "=PRODUCT(1+B8:B43)",
        "=((PRODUCT(1+'A'!B8:B43))^(12/36))-1",
        "=SUM(B2:B9*C2:C9)",
        "=SUM(IF(B2:B9>0,1,0))",
        "=MAX(data!C3:C40-1)",
    ],
)
def test_formulas_that_need_array_evaluation_are_found(formula: str) -> None:
    assert needs_array_evaluation(formula)


@pytest.mark.parametrize(
    "formula",
    [
        "=PRODUCT(L8:L43)",
        "=SUM(B8:B43)/COUNT(B8:B43)",
        "=PRODUCT('A'!L8:L43)^(12/36)-1",
        "=IF(ISNUMBER(B3),1+B3,1)",
        "=SUMPRODUCT((B2:B9>0)*C2:C9)",
        "=1+SUM(rank!D2:D9)",
        "=J8/J7-1",
    ],
)
def test_formulas_that_any_excel_evaluates_pass(formula: str) -> None:
    assert not needs_array_evaluation(formula)
