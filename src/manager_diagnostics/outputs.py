"""Atomic publish of paired workbook and JSON outputs."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any


def publish_pair(
    out_dir: Path,
    stem: str,
    write_workbook: Callable[[Path], None],
    payload: dict[str, Any],
) -> None:
    """Write workbook and JSON atomically, or leave the previous pair unchanged on failure."""
    out_dir.mkdir(parents=True, exist_ok=True)
    finals = (out_dir / f"{stem}.xlsx", out_dir / f"{stem}.json")
    for final in finals:
        if final.is_dir():
            raise OSError(f"{final} is a folder, not a file")

    staged = tuple(final.with_name(f".{final.name}.staging") for final in finals)
    xlsx_final, json_final = finals
    previous_workbook = xlsx_final.read_bytes() if xlsx_final.is_file() else None

    try:
        write_workbook(staged[0])
        staged[1].write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        staged[0].replace(xlsx_final)
        try:
            staged[1].replace(json_final)
        except OSError:
            if previous_workbook is not None:
                xlsx_final.write_bytes(previous_workbook)
            else:
                xlsx_final.unlink(missing_ok=True)
            raise
    finally:
        for source in staged:
            source.unlink(missing_ok=True)
