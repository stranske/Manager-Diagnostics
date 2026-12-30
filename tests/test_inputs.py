"""Tests for the shared monthly CSV reader.

Deliberate-break (regression guard for issue #42): with ``inputs.py`` from commit 672ae88
(parent of the fix), ``test_truncated_csv_inside_quoted_field_is_rejected`` fails (no
``InputError``—the reader accepts net_return 0.2 with a missing gross column). With the fix
at HEAD it passes. Reproduce with::

    cp src/manager_diagnostics/inputs.py /tmp/inputs_fixed.py
    git show 672ae88:src/manager_diagnostics/inputs.py > src/manager_diagnostics/inputs.py
    python -m pytest tests/test_inputs.py::test_truncated_csv_inside_quoted_field_is_rejected --no-cov
    cp /tmp/inputs_fixed.py src/manager_diagnostics/inputs.py
"""

from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path

import pytest

from manager_diagnostics.inputs import InputError, MonthlyTable, month_index, read_monthly_csv


def _write(tmp_path: Path, text: str, name: str = "returns.csv") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_reads_months_and_columns(tmp_path: Path) -> None:
    table = read_monthly_csv(
        _write(tmp_path, "month,net_return,gross_return\n2024-11,0.01,0.012\n2024-12,-0.02,\n")
    )
    assert table == MonthlyTable(
        months=("2024-11", "2024-12"),
        columns={"net_return": (0.01, -0.02), "gross_return": (0.012, None)},
    )


def test_year_end_is_consecutive(tmp_path: Path) -> None:
    table = read_monthly_csv(_write(tmp_path, "month,r\n2024-12,0.01\n2025-01,0.02\n"))
    assert table.months == ("2024-12", "2025-01")
    assert month_index("2025-01") - month_index("2024-12") == 1


_TRUNCATED_RETURNS_CSV = 'month,net_return,gross_return\n2026-01,0.1,0.11\n2026-02,"0.2'


def test_truncated_csv_stdlib_parser_yields_short_last_row() -> None:
    """Document adversarial-panel scenario: csv.reader closes the quote at EOF."""
    rows = list(csv.reader(StringIO(_TRUNCATED_RETURNS_CSV)))
    assert rows[-1] == ["2026-02", "0.2"]


@pytest.mark.parametrize(
    "text",
    [
        _TRUNCATED_RETURNS_CSV,
        _TRUNCATED_RETURNS_CSV.replace("gross_return", 'gross"return'),
    ],
    ids=["ordinary-header", "literal-quote-in-header"],
)
def test_truncated_csv_inside_quoted_field_is_rejected(tmp_path: Path, text: str) -> None:
    """A partial export that ends mid-quoted-field must not parse as valid returns."""
    with pytest.raises(InputError, match=r"row 3.*quoted field is not closed") as caught:
        read_monthly_csv(_write(tmp_path, text))
    assert "returns.csv" in str(caught.value)


def test_reads_literal_and_escaped_quotes_in_column_names(tmp_path: Path) -> None:
    table = read_monthly_csv(
        _write(tmp_path, 'month,net"return,"gross""return"\n2026-01,0.01,"0.02"\n')
    )
    assert table.columns == {'net"return': (0.01,), 'gross"return': (0.02,)}


def test_preserves_crlf_inside_quoted_column_name(tmp_path: Path) -> None:
    path = tmp_path / "returns.csv"
    path.write_bytes(b'month,"net\r\nreturn"\r\n2026-01,0.01\r\n')

    assert read_monthly_csv(path).column("net\r\nreturn") == (0.01,)


def test_reports_csv_syntax_errors_with_file_and_row(tmp_path: Path) -> None:
    with pytest.raises(InputError, match=r"returns\.csv row 2:"):
        read_monthly_csv(_write(tmp_path, 'month,r\n2026-01,"0.0"x\n'))


def test_blank_rows_and_short_rows_are_tolerated(tmp_path: Path) -> None:
    table = read_monthly_csv(_write(tmp_path, "month,a,b\n2024-01,0.01\n\n2024-02,0.02,0.03\n"))
    assert table.column("b") == (None, 0.03)


def test_a_byte_order_mark_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "returns.csv"
    path.write_bytes(b"\xef\xbb\xbfmonth,r\n2024-01,0.01\n")
    assert read_monthly_csv(path).column("r") == (0.01,)


def test_levels_are_read_when_returns_is_false(tmp_path: Path) -> None:
    table = read_monthly_csv(_write(tmp_path, "month,nav\n2024-01,104.5\n"), returns=False)
    assert table.column("nav") == (104.5,)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "the file is empty"),
        ("date,r\n2024-01,0.01\n", "first column must be named 'month'"),
        ("month\n2024-01\n", "no value column"),
        ("month,r,r\n2024-01,0.01,0.02\n", "two columns share a name"),
        ("month,r\n", "no data rows"),
        ("month,r\n2024-13,0.01\n", "row 2: month '2024-13' is not in YYYY-MM form"),
        ("month,r\n2024-01,0.01\n2024-03,0.02\n", "row 3: month 2024-03 does not follow"),
        ("month,r\n2024-02,0.01\n2024-01,0.02\n", "row 3: month 2024-01 does not follow"),
        ("month,r\n2024-01,abc\n", "row 2: r value 'abc' is not a number"),
        ("month,r\n2024-01,2.0\n", "row 2: r value 2.0 looks like a percentage"),
        ("month,r\n2024-01,0.01,0.02\n", "row 2: 2 values for 1 columns"),
        ("month,r\n2024-01,nan\n", "row 2: r value 'nan' is not a finite number"),
        ("month,r\n2024-01,inf\n", "row 2: r value 'inf' is not a finite number"),
        ("month,nav\n2024-01,-inf\n", "row 2: nav value '-inf' is not a finite number"),
    ],
)
def test_format_errors_name_the_file_and_row(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(InputError, match=message) as caught:
        read_monthly_csv(_write(tmp_path, text))
    assert "returns.csv" in str(caught.value)


def test_a_missing_column_names_the_columns_present(tmp_path: Path) -> None:
    table = read_monthly_csv(_write(tmp_path, "month,net_return\n2024-01,0.01\n"))
    with pytest.raises(InputError, match="no column 'gross_return'; columns present: net_return"):
        table.column("gross_return")
