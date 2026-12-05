"""CSV exports of the synced data (open directly in Excel).

Every export is read-only, comes from the local database for the company synced
most recently, and leaves out the raw QuickBooks XML.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date

from .db import Database

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# dataset -> (table, extra WHERE, date column or None, description)
DATASETS: dict[str, tuple[str, str, str | None, str]] = {
    "transactions": ("transactions", "", "txn_date", "One row per transaction (all synced types)"),
    "transaction_lines": ("transaction_lines", "", "txn_date", "One row per transaction line"),
    "customers": ("customers", " AND COALESCE(sublevel, 0) = 0", None, "Customers (top level)"),
    "jobs": ("customers", " AND COALESCE(sublevel, 0) > 0", None, "Jobs (sub-customers)"),
    "vendors": ("vendors", "", None, "Vendors"),
    "items": ("items", "", None, "Items (products, services, tax items...)"),
    "accounts": ("accounts", "", None, "Chart of accounts"),
    "sales_reps": ("sales_reps", "", None, "Sales reps"),
    "tax_codes": ("tax_codes", "", None, "Sales tax codes"),
    "general_ledger": ("ledger_lines", "", "txn_date",
                       "General Ledger: every posting line (all transaction types, incl. payroll)"),
    "other_names": ("other_lists", "", None, "Employees, classes and other names"),
}
_SKIP = {"raw_xml", "company_file"}


class ExportError(ValueError):
    pass


def _check_dates(from_date: str | None, to_date: str | None) -> None:
    for d in (from_date, to_date):
        if d is not None:
            if not _DATE_RE.match(d):
                raise ExportError("Dates must look like 2040-01-31")
            date.fromisoformat(d)


def _csv(header: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel reads accents correctly


from .qbwc.sync_tasks import ALL_TXN_TYPES

TXN_TYPES = set(ALL_TXN_TYPES)
TYPED_TABLES = ("transactions", "transaction_lines")


def dataset_rows(db: Database, company_file: str, name: str, from_date: str | None = None,
                 to_date: str | None = None, txn_type: str | None = None) -> tuple[list[str], list[list]]:
    if name not in DATASETS:
        raise ExportError(f"Unknown export {name!r}. Available: {', '.join(DATASETS)}")
    _check_dates(from_date, to_date)
    if txn_type is not None and txn_type not in TXN_TYPES:
        raise ExportError(f"Unknown transaction type {txn_type!r}")
    table, where, date_col, _ = DATASETS[name]
    with db.connect() as conn:
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})") if r["name"] not in _SKIP]
        params: list = [company_file]
        if table == "transaction_lines":
            # add the transaction's date, number and name so each line stands on its own
            select = ("t.txn_date, t.ref_number, t.entity_name AS transaction_name, "
                      + ", ".join(f"l.{c}" for c in cols))
            sql = (f"SELECT {select} FROM transaction_lines l JOIN transactions t ON "
                   "t.company_file = l.company_file AND t.txn_type = l.txn_type AND t.txn_id = l.txn_id "
                   "WHERE l.company_file = ?")
            header = ["txn_date", "ref_number", "transaction_name", *cols]
            dcol = "t.txn_date"
        else:
            sql = f"SELECT {', '.join(cols)} FROM {table} WHERE company_file = ?{where}"
            header = cols
            dcol = date_col
        if dcol and from_date:
            sql += f" AND {dcol} >= ?"
            params.append(from_date)
        if dcol and to_date:
            sql += f" AND {dcol} <= ?"
            params.append(to_date)
        if txn_type and table in TYPED_TABLES:
            sql += (" AND l.txn_type = ?" if table == "transaction_lines" else " AND txn_type = ?")
            params.append(txn_type)
        sql += " ORDER BY txn_date, period_start, line_no" if table == "ledger_lines" else " ORDER BY 1"
        rows = [list(r) for r in conn.execute(sql, params).fetchall()]
    return header, rows


def dataset_csv(db: Database, company_file: str, name: str, from_date: str | None = None,
                to_date: str | None = None, txn_type: str | None = None) -> bytes:
    return _csv(*dataset_rows(db, company_file, name, from_date, to_date, txn_type))


def report_csv(db: Database, company_file: str, report_key: str, period: str) -> bytes:
    snap = db.get_report(company_file, report_key, period)
    if not snap:
        raise ExportError(f"No {report_key} report stored for period {period!r}")
    from .ai.tools import _with_levels  # same indentation logic the chat uses
    rows = _with_levels(snap["rows"])
    header = ["level", "kind", "line", *snap["columns"]]
    return _csv(header, [[r["level"], r["kind"], r["line"], *[r.get(c, "") for c in snap["columns"]]]
                         for r in rows])
