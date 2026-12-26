"""Atomic publish of paired workbook and JSON outputs."""

from __future__ import annotations

import json
import shutil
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
    backup = xlsx_final.with_name(f".{xlsx_final.name}.backup")
    has_backup = False
    if xlsx_final.is_file():
        if backup.is_file():
            raise OSError(
                f"{backup} is a recovery backup from a failed publish; "
                "remove or recover it before retrying"
            )
        try:
            shutil.copy2(xlsx_final, backup)
        except OSError:
            backup.unlink(missing_ok=True)
            raise
        has_backup = True
    retain_backup = False

    try:
        write_workbook(staged[0])
        staged[1].write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        for source, final in zip(staged, finals, strict=True):
            if final.is_file():
                shutil.copymode(final, source)
        staged[0].replace(xlsx_final)
        try:
            staged[1].replace(json_final)
        except OSError:
            if has_backup:
                retain_backup = True
                backup.replace(xlsx_final)
                retain_backup = False
            else:
                xlsx_final.unlink(missing_ok=True)
            raise
    finally:
        for source in staged:
            source.unlink(missing_ok=True)
        if has_backup and not retain_backup:
            backup.unlink(missing_ok=True)
