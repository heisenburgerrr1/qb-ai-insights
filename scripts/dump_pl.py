"""Show the Profit & Loss report rows stored for one month (diagnostics).

Usage (from the project folder, in PowerShell):
    .\\dump_pl.bat              -> lists the months stored
    .\\dump_pl.bat 2040-06      -> prints every stored row for June 2040
Prints account names and amounts from the sample company only; nothing else.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "app.db"


def main(argv: list[str]) -> int:
    if not DB.exists():
        print(f"No database at {DB}")
        return 1
    conn = sqlite3.connect(DB)
    if len(argv) < 2:
        months = [r[0] for r in conn.execute(
            "SELECT DISTINCT substr(period_start, 1, 7) FROM pl_lines ORDER BY 1")]
        print("Months stored:", ", ".join(months) or "(none)")
        print("Run again with one of them, e.g.  .\\dump_pl.bat", months[-1] if months else "2040-06")
        return 0
    month = argv[1][:7]
    rows = conn.execute(
        "SELECT row_no, row_kind, section, label, amount, basis FROM pl_lines "
        "WHERE substr(period_start, 1, 7) = ? ORDER BY row_no", (month,)).fetchall()
    if not rows:
        print(f"No rows stored for {month}")
        return 1
    print(f"P&L rows stored for {month} (basis: {rows[0][5]})")
    print(f"{'#':>3}  {'kind':<12} {'section':<16} {'label':<40} {'amount':>14}")
    for n, kind, section, label, amount, _ in rows:
        print(f"{n:>3}  {kind:<12} {str(section or '-'):<16} {str(label or '-')[:40]:<40} {str(amount or ''):>14}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
