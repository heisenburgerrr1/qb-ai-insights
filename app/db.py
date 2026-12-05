"""SQLite storage for the prototype.

Plain SQL through the standard library keeps Milestone 1 dependency-free.
Tables are keyed by the QuickBooks company file path so the same schema can
hold several companies later (and move to PostgreSQL / SQL Server).
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
-- v0.9: employees, classes and other names (to find names; payroll detail is in the ledger)
CREATE TABLE IF NOT EXISTS other_lists (
    company_file  TEXT NOT NULL,
    list_id       TEXT NOT NULL,
    kind          TEXT,
    name          TEXT,
    full_name     TEXT,
    is_active     TEXT,
    time_modified TEXT,
    raw_xml       TEXT,
    synced_at     TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);
-- v0.9: every posting line from QuickBooks' General Ledger, one month per batch.
-- Covers every transaction type, including paycheques, deposits and transfers.
CREATE TABLE IF NOT EXISTS ledger_lines (
    company_file  TEXT NOT NULL,
    period_start  TEXT NOT NULL,
    line_no       INTEGER NOT NULL,
    txn_type      TEXT,
    txn_date      TEXT,
    ref_number    TEXT,
    name          TEXT,
    memo          TEXT,
    account       TEXT,
    split_account TEXT,
    class_name    TEXT,
    debit         TEXT,
    credit        TEXT,
    amount        TEXT,
    txn_id        TEXT,
    PRIMARY KEY (company_file, period_start, line_no)
);
CREATE INDEX IF NOT EXISTS idx_ledger_date ON ledger_lines (company_file, txn_date);
CREATE INDEX IF NOT EXISTS idx_ledger_account ON ledger_lines (company_file, account);
CREATE INDEX IF NOT EXISTS idx_ledger_name ON ledger_lines (company_file, name);
CREATE TABLE IF NOT EXISTS ledger_periods (
    company_file  TEXT NOT NULL,
    period_start  TEXT NOT NULL,
    period_end    TEXT NOT NULL,
    lines         INTEGER NOT NULL,
    synced_at     TEXT NOT NULL,
    PRIMARY KEY (company_file, period_start)
);
-- Saved conversations (v0.8). Stay on this computer; can be turned off or deleted in Settings.
CREATE TABLE IF NOT EXISTS chats (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company_file TEXT,
    title        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chats_company ON chats (company_file, updated_at);
CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL REFERENCES chats (id) ON DELETE CASCADE,
    role       TEXT NOT NULL,
    text       TEXT NOT NULL,
    extra_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_chat ON chat_messages (chat_id, id);
-- Which company file each Web Connector login synced last (for syncing while
-- QuickBooks is closed, the app must tell the Web Connector which file to open).
CREATE TABLE IF NOT EXISTS qbwc_logins (
    username     TEXT NOT NULL,
    company_file TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    PRIMARY KEY (username, company_file)
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket          TEXT NOT NULL UNIQUE,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL,          -- running | success | error | rejected
    company_file    TEXT,
    qbxml_country   TEXT,
    qbxml_major     TEXT,
    qbxml_minor     TEXT,
    qbxml_version_used TEXT,
    requests_sent   INTEGER NOT NULL DEFAULT 0,
    responses_ok    INTEGER NOT NULL DEFAULT 0,
    error_message   TEXT
);

CREATE TABLE IF NOT EXISTS qb_host (
    company_file    TEXT PRIMARY KEY,
    product_name    TEXT,
    major_version   TEXT,
    minor_version   TEXT,
    country         TEXT,
    supported_qbxml_versions TEXT,
    is_automatic_login TEXT,
    qb_file_mode    TEXT,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company (
    company_file    TEXT PRIMARY KEY,
    company_name    TEXT,
    legal_name      TEXT,
    is_sample_company TEXT,
    addr_line1      TEXT,
    city            TEXT,
    province        TEXT,
    postal_code     TEXT,
    country         TEXT,
    phone           TEXT,
    email           TEXT,
    first_month_fiscal_year TEXT,
    updated_at      TEXT NOT NULL,
    last_run_id     INTEGER REFERENCES sync_runs(id)
);

CREATE TABLE IF NOT EXISTS accounts (
    company_file    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    name            TEXT,
    full_name       TEXT,
    is_active       TEXT,
    parent_name     TEXT,
    sublevel        INTEGER,
    account_type    TEXT,
    special_account_type TEXT,
    account_number  TEXT,
    description     TEXT,
    balance         TEXT,       -- exact decimal string from QuickBooks
    total_balance   TEXT,
    currency        TEXT,
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);

CREATE TABLE IF NOT EXISTS customers (
    company_file    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    name            TEXT,
    full_name       TEXT,
    is_active       TEXT,
    parent_name     TEXT,       -- set for jobs (sub-customers)
    sublevel        INTEGER,
    company_name    TEXT,
    first_name      TEXT,
    last_name       TEXT,
    city            TEXT,
    province        TEXT,
    postal_code     TEXT,
    country         TEXT,
    phone           TEXT,
    email           TEXT,
    customer_type   TEXT,
    terms           TEXT,
    sales_tax_code  TEXT,
    balance         TEXT,
    total_balance   TEXT,       -- includes the customer's jobs
    currency        TEXT,
    job_status      TEXT,
    job_start_date  TEXT,
    job_projected_end_date TEXT,
    job_end_date    TEXT,
    job_description TEXT,
    job_type        TEXT,
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);

CREATE TABLE IF NOT EXISTS vendors (
    company_file    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    name            TEXT,
    is_active       TEXT,
    company_name    TEXT,
    city            TEXT,
    province        TEXT,
    postal_code     TEXT,
    country         TEXT,
    phone           TEXT,
    email           TEXT,
    vendor_type     TEXT,
    terms           TEXT,
    balance         TEXT,
    currency        TEXT,
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);

CREATE TABLE IF NOT EXISTS items (
    company_file    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    item_type       TEXT,               -- Inventory, Service, NonInventory, OtherCharge, ...
    name            TEXT,
    full_name       TEXT,
    is_active       TEXT,
    parent_name     TEXT,
    sublevel        INTEGER,
    description     TEXT,
    sales_price     TEXT,
    purchase_cost   TEXT,
    income_account  TEXT,
    expense_account TEXT,               -- COGS or expense account used when bought
    asset_account   TEXT,               -- inventory asset account
    quantity_on_hand TEXT,
    average_cost    TEXT,
    sales_tax_code  TEXT,
    tax_rate        TEXT,               -- sales tax items only
    tax_agency      TEXT,               -- sales tax items only
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);

CREATE TABLE IF NOT EXISTS tax_codes (
    company_file    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    name            TEXT,
    is_active       TEXT,
    is_taxable      TEXT,
    description     TEXT,
    sales_tax_item  TEXT,
    purchase_tax_item TEXT,
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);

CREATE TABLE IF NOT EXISTS sales_reps (
    company_file    TEXT NOT NULL,
    list_id         TEXT NOT NULL,
    initial         TEXT,               -- what transactions show (SalesRepRef)
    name            TEXT,               -- the employee/vendor/other name behind the initials
    is_active       TEXT,
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, list_id)
);

-- Whole QuickBooks summary reports (all columns), one per report and period.
CREATE TABLE IF NOT EXISTS report_snapshots (
    company_file    TEXT NOT NULL,
    report_key      TEXT NOT NULL,      -- e.g. inventory_valuation
    period          TEXT NOT NULL,      -- 'all', 'as_of' or a year 'YYYY'
    from_date       TEXT,
    to_date         TEXT,
    columns_json    TEXT NOT NULL,
    rows_json       TEXT NOT NULL,
    basis           TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, report_key, period)
);

-- One row per (company file, list). last_time_modified is the newest
-- TimeModified QuickBooks returned, used for the next incremental sync.
CREATE TABLE IF NOT EXISTS sync_state (
    company_file    TEXT NOT NULL,
    entity          TEXT NOT NULL,
    last_time_modified TEXT,
    last_synced_at  TEXT,
    last_mode       TEXT,       -- full | incremental
    records_last_run INTEGER,
    PRIMARY KEY (company_file, entity)
);

-- Milestone 3: transactions (one row per QuickBooks transaction) and their lines.
-- Amounts are the exact decimal strings QuickBooks sent, in the transaction's currency.
CREATE TABLE IF NOT EXISTS transactions (
    company_file    TEXT NOT NULL,
    txn_type        TEXT NOT NULL,      -- Invoice, Bill, Check, ...
    txn_id          TEXT NOT NULL,
    txn_number      TEXT,
    txn_date        TEXT,               -- YYYY-MM-DD
    ref_number      TEXT,
    entity_name     TEXT,               -- customer / vendor / payee
    account_name    TEXT,               -- AR, AP, bank or card account
    due_date        TEXT,
    subtotal        TEXT,               -- before sales tax (sales documents)
    tax_total       TEXT,
    total_amount    TEXT,
    balance_remaining TEXT,             -- open amount (invoices, bills, credits)
    is_paid         TEXT,
    memo            TEXT,
    currency        TEXT,
    exchange_rate   TEXT,
    time_created    TEXT,
    time_modified   TEXT,
    raw_xml         TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, txn_type, txn_id)
);
CREATE INDEX IF NOT EXISTS ix_txn_date ON transactions (company_file, txn_date);
CREATE INDEX IF NOT EXISTS ix_txn_entity ON transactions (company_file, entity_name);

CREATE TABLE IF NOT EXISTS transaction_lines (
    company_file    TEXT NOT NULL,
    txn_type        TEXT NOT NULL,
    txn_id          TEXT NOT NULL,
    line_no         INTEGER NOT NULL,
    line_kind       TEXT,               -- sales | expense | item | debit | credit | applied
    txn_line_id     TEXT,
    account_name    TEXT,
    item_name       TEXT,
    entity_name     TEXT,
    description     TEXT,
    quantity        TEXT,
    rate            TEXT,
    amount          TEXT,
    tax_code        TEXT,
    class_name      TEXT,
    applied_txn_id  TEXT,
    PRIMARY KEY (company_file, txn_type, txn_id, line_no)
);

-- Rows of QuickBooks' own Profit & Loss report, one report per month.
CREATE TABLE IF NOT EXISTS pl_lines (
    company_file    TEXT NOT NULL,
    period_start    TEXT NOT NULL,      -- YYYY-MM-DD
    period_end      TEXT NOT NULL,
    row_no          INTEGER NOT NULL,
    row_kind        TEXT NOT NULL,      -- TextRow | DataRow | SubtotalRow | TotalRow
    label           TEXT,
    section         TEXT,               -- Income, CostOfGoodsSold, Expense, OtherIncome, OtherExpense
    amount          TEXT,
    basis           TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, period_start, row_no)
);

-- Rows of QuickBooks' own Balance Sheet report, one report per as-of date.
CREATE TABLE IF NOT EXISTS bs_lines (
    company_file    TEXT NOT NULL,
    as_of           TEXT NOT NULL,      -- YYYY-MM-DD
    row_no          INTEGER NOT NULL,
    row_kind        TEXT NOT NULL,
    label           TEXT,
    amount          TEXT,
    basis           TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, as_of, row_no)
);

-- QuickBooks' own Expenses by Vendor Summary, one report per calendar year with activity.
CREATE TABLE IF NOT EXISTS vendor_expense_years (
    company_file    TEXT NOT NULL,
    year            INTEGER NOT NULL,
    row_no          INTEGER NOT NULL,
    row_kind        TEXT NOT NULL,
    label           TEXT,
    amount          TEXT,
    synced_at       TEXT NOT NULL,
    PRIMARY KEY (company_file, year, row_no)
);

CREATE TABLE IF NOT EXISTS sync_task_errors (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES sync_runs(id),
    task            TEXT NOT NULL,
    message         TEXT NOT NULL,
    at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_responses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER NOT NULL REFERENCES sync_runs(id),
    label           TEXT NOT NULL,
    received_at     TEXT NOT NULL,
    status_summary  TEXT,
    xml             TEXT
);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn) -> None:
        """Add columns introduced after a database was first created, and fill
        them from the raw XML already stored (no re-sync needed)."""
        from .qbwc.parsers import parse_customer_ret, parse_item_ret
        from defusedxml import ElementTree as SafeET
        for table, new_cols, parser in (
            ("customers", ("job_start_date", "job_projected_end_date", "job_end_date",
                           "job_description", "job_type"), parse_customer_ret),
            ("items", ("tax_rate", "tax_agency"), parse_item_ret),
        ):
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            missing = [c for c in new_cols if c not in have]
            for c in missing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {c} TEXT")
            if missing:  # fill the new columns from the XML already stored
                for r in conn.execute(f"SELECT company_file, list_id, raw_xml FROM {table} "
                                      "WHERE raw_xml IS NOT NULL").fetchall():
                    try:
                        parsed = parser(SafeET.fromstring(r["raw_xml"]))
                    except Exception:
                        continue
                    conn.execute(f"UPDATE {table} SET " + ", ".join(f"{c} = ?" for c in missing)
                                 + " WHERE company_file = ? AND list_id = ?",
                                 (*[parsed.get(c) for c in missing], r["company_file"], r["list_id"]))
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
        if "sales_rep" not in cols:
            conn.execute("ALTER TABLE transactions ADD COLUMN sales_rep TEXT")
            import re as _re
            rows = conn.execute(
                "SELECT company_file, txn_type, txn_id, raw_xml FROM transactions "
                "WHERE raw_xml LIKE '%<SalesRepRef>%'").fetchall()
            for r in rows:
                m = _re.search(r"<SalesRepRef>.*?<FullName>(.*?)</FullName>", r["raw_xml"], _re.S)
                if m:
                    conn.execute("UPDATE transactions SET sales_rep = ? WHERE company_file = ? AND "
                                 "txn_type = ? AND txn_id = ?",
                                 (m.group(1).strip(), r["company_file"], r["txn_type"], r["txn_id"]))

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- General Ledger lines --------------------------------------------------------
    _LEDGER_COLS = ("txn_type", "txn_date", "ref_number", "name", "memo", "account", "split_account",
                    "class_name", "debit", "credit", "amount", "txn_id")

    def replace_ledger_period(self, company_file: str, start: str, end: str, rows: list[dict]) -> None:
        cols = self._LEDGER_COLS
        with self.connect() as conn:
            conn.execute("DELETE FROM ledger_lines WHERE company_file = ? AND period_start = ?", (company_file, start))
            conn.executemany(
                f"INSERT INTO ledger_lines (company_file, period_start, line_no, {', '.join(cols)}) "
                f"VALUES (?, ?, ?, {', '.join('?' for _ in cols)})",
                [(company_file, start, i, *[r.get(c) for c in cols]) for i, r in enumerate(rows)])
            conn.execute("INSERT INTO ledger_periods (company_file, period_start, period_end, lines, synced_at) "
                         "VALUES (?, ?, ?, ?, ?) ON CONFLICT (company_file, period_start) DO UPDATE SET "
                         "period_end = excluded.period_end, lines = excluded.lines, synced_at = excluded.synced_at",
                         (company_file, start, end, len(rows), now_utc()))

    def ledger_periods(self, company_file: str) -> list[dict]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM ledger_periods WHERE company_file = ? ORDER BY period_start", (company_file,))]

    def ledger_summary(self, company_file: str) -> dict:
        periods = self.ledger_periods(company_file)
        if not periods:
            return {"months": 0, "lines": 0, "first": None, "last": None, "oldest_refresh": None}
        return {"months": len(periods), "lines": sum(p["lines"] for p in periods),
                "first": periods[0]["period_start"][:7], "last": periods[-1]["period_start"][:7],
                "oldest_refresh": min(p["synced_at"] for p in periods)}

    def txn_months_modified_since(self, company_file: str, since: str) -> set[str]:
        """Months (YYYY-MM-01) of synced transactions created or changed after `since` (UTC)."""
        with self.connect() as conn:
            rows = conn.execute("SELECT DISTINCT substr(txn_date, 1, 7) AS m FROM transactions WHERE "
                                "company_file = ? AND synced_at > ? AND txn_date IS NOT NULL",
                                (company_file, since)).fetchall()
        return {f"{r['m']}-01" for r in rows if r["m"]}

    # ---- chat history ------------------------------------------------------
    def create_chat(self, company_file: str | None, title: str) -> int:
        stamp = now_utc()
        with self.connect() as conn:
            cur = conn.execute("INSERT INTO chats (company_file, title, created_at, updated_at) "
                               "VALUES (?, ?, ?, ?)", (company_file, title, stamp, stamp))
            return int(cur.lastrowid)

    def add_chat_message(self, chat_id: int, role: str, text: str, extra_json: str | None = None) -> None:
        stamp = now_utc()
        with self.connect() as conn:
            conn.execute("INSERT INTO chat_messages (chat_id, role, text, extra_json, created_at) "
                         "VALUES (?, ?, ?, ?, ?)", (chat_id, role, text, extra_json, stamp))
            conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (stamp, chat_id))

    def list_chats(self, company_file: str | None, limit: int = 100) -> list[dict]:
        sql = ("SELECT c.id, c.title, c.company_file, c.created_at, c.updated_at, "
               "(SELECT COUNT(*) FROM chat_messages m WHERE m.chat_id = c.id) AS messages FROM chats c ")
        params: tuple = ()
        if company_file:
            sql += "WHERE c.company_file = ? "
            params = (company_file,)
        sql += "ORDER BY c.updated_at DESC, c.id DESC LIMIT ?"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, (*params, limit))]

    def get_chat(self, chat_id: int) -> dict | None:
        with self.connect() as conn:
            chat = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if not chat:
                return None
            msgs = conn.execute("SELECT role, text, extra_json, created_at FROM chat_messages "
                                "WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
        return {**dict(chat), "messages": [dict(m) for m in msgs]}

    def delete_chat(self, chat_id: int) -> bool:
        with self.connect() as conn:
            conn.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
            return conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,)).rowcount > 0

    def delete_all_chats(self) -> int:
        with self.connect() as conn:
            conn.execute("DELETE FROM chat_messages")
            return conn.execute("DELETE FROM chats").rowcount

    # ---- Web Connector logins ---------------------------------------------------
    def remember_login(self, username: str, company_file: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO qbwc_logins (username, company_file, last_seen) VALUES (?, ?, ?) "
                         "ON CONFLICT (username, company_file) DO UPDATE SET last_seen = excluded.last_seen",
                         (username, company_file, now_utc()))

    def login_company(self, username: str) -> str | None:
        """The company file this login syncs, only if it has only ever synced one
        (a login shared by several files can't say which one to open)."""
        with self.connect() as conn:
            rows = conn.execute("SELECT DISTINCT company_file FROM qbwc_logins WHERE username = ?",
                                (username,)).fetchall()
        return rows[0]["company_file"] if len(rows) == 1 else None

    def logins(self) -> list[dict]:
        with self.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM qbwc_logins ORDER BY username, last_seen DESC")]
        shared = {r["username"] for r in rows if sum(x["username"] == r["username"] for x in rows) > 1}
        return [{**r, "shared": r["username"] in shared} for r in rows]

    # ---- sync runs -------------------------------------------------------
    def start_run(self, ticket: str, status: str = "running") -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO sync_runs (ticket, started_at, status) VALUES (?, ?, ?)",
                (ticket, now_utc(), status),
            )
            return int(cur.lastrowid)

    def update_run(self, run_id: int, **fields) -> None:
        if not fields:
            return
        allowed = {
            "finished_at", "status", "company_file", "qbxml_country", "qbxml_major",
            "qbxml_minor", "qbxml_version_used", "requests_sent", "responses_ok",
            "error_message",
        }
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unknown sync_runs fields: {bad}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self.connect() as conn:
            conn.execute(f"UPDATE sync_runs SET {cols} WHERE id = ?", (*fields.values(), run_id))

    def finish_run(self, run_id: int, status: str, error: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE sync_runs SET status = ?, finished_at = ?, "
                "error_message = COALESCE(?, error_message) "
                "WHERE id = ? AND finished_at IS NULL",
                (status, now_utc(), error, run_id),
            )

    # ---- extracted data ---------------------------------------------------
    def upsert_host(self, company_file: str, host: dict) -> None:
        cols = list(host)
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO qb_host (company_file, {', '.join(cols)}, updated_at) "
                f"VALUES (?, {', '.join('?' for _ in cols)}, ?) "
                f"ON CONFLICT(company_file) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in cols)
                + ", updated_at = excluded.updated_at",
                (company_file, *host.values(), now_utc()),
            )

    def upsert_company(self, company_file: str, company: dict, run_id: int | None) -> None:
        cols = list(company)
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO company (company_file, {', '.join(cols)}, updated_at, last_run_id) "
                f"VALUES (?, {', '.join('?' for _ in cols)}, ?, ?) "
                f"ON CONFLICT(company_file) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in cols)
                + ", updated_at = excluded.updated_at, "
                "last_run_id = COALESCE(excluded.last_run_id, company.last_run_id)",
                (company_file, *company.values(), now_utc(), run_id),
            )

    LIST_TABLES = ("accounts", "customers", "vendors", "items", "sales_reps", "tax_codes", "other_lists")

    def upsert_list_rows(self, table: str, company_file: str, rows: list[dict]) -> int:
        """Insert or update list records keyed by (company_file, ListID).
        Re-syncing the same record updates it; it never creates a duplicate."""
        if table not in self.LIST_TABLES:
            raise ValueError(f"Unknown list table {table!r}")
        rows = [r for r in rows if r.get("list_id")]
        if not rows:
            return 0
        cols = list(rows[0])
        with self.connect() as conn:
            known = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            bad = set(cols) - known
            if bad:
                raise ValueError(f"Unknown columns for {table}: {bad}")
            sql = (
                f"INSERT INTO {table} (company_file, {', '.join(cols)}, synced_at) "
                f"VALUES (?, {', '.join('?' for _ in cols)}, ?) "
                f"ON CONFLICT(company_file, list_id) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in cols if c != "list_id")
                + ", synced_at = excluded.synced_at"
            )
            stamp = now_utc()
            conn.executemany(sql, [(company_file, *[r.get(c) for c in cols], stamp) for r in rows])
        return len(rows)

    def list_ids(self, table: str, company_file: str) -> set[str]:
        if table not in self.LIST_TABLES:
            raise ValueError(f"Unknown list table {table!r}")
        with self.connect() as conn:
            return {r[0] for r in conn.execute(
                f"SELECT list_id FROM {table} WHERE company_file = ?", (company_file,))}

    def delete_list_rows(self, table: str, company_file: str, ids: set[str]) -> int:
        if table not in self.LIST_TABLES:
            raise ValueError(f"Unknown list table {table!r}")
        with self.connect() as conn:
            conn.executemany(f"DELETE FROM {table} WHERE company_file = ? AND list_id = ?",
                             [(company_file, i) for i in ids])
        return len(ids)

    # ---- transactions (Milestone 3) -------------------------------------------
    TXN_COLS = ("txn_number", "txn_date", "ref_number", "entity_name", "account_name", "due_date",
                "subtotal", "tax_total", "total_amount", "balance_remaining", "is_paid", "memo",
                "currency", "exchange_rate", "time_created", "time_modified", "raw_xml", "sales_rep")
    LINE_COLS = ("line_kind", "txn_line_id", "account_name", "item_name", "entity_name",
                 "description", "quantity", "rate", "amount", "tax_code", "class_name",
                 "applied_txn_id")

    def upsert_transactions(self, company_file: str, txn_type: str,
                            txns: list[tuple[dict, list[dict]]]) -> int:
        """Insert or replace transactions and their lines, keyed by TxnID."""
        stamp = now_utc()
        cols = self.TXN_COLS
        sql = (f"INSERT INTO transactions (company_file, txn_type, txn_id, {', '.join(cols)}, synced_at) "
               f"VALUES (?, ?, ?, {', '.join('?' for _ in cols)}, ?) "
               "ON CONFLICT(company_file, txn_type, txn_id) DO UPDATE SET "
               + ", ".join(f"{c} = excluded.{c}" for c in cols) + ", synced_at = excluded.synced_at")
        line_sql = (f"INSERT INTO transaction_lines (company_file, txn_type, txn_id, line_no, "
                    f"{', '.join(self.LINE_COLS)}) VALUES (?, ?, ?, ?, "
                    f"{', '.join('?' for _ in self.LINE_COLS)})")
        n = 0
        with self.connect() as conn:
            for header, lines in txns:
                txn_id = header.get("txn_id")
                if not txn_id:
                    continue
                conn.execute(sql, (company_file, txn_type, txn_id,
                                   *[header.get(c) for c in cols], stamp))
                conn.execute("DELETE FROM transaction_lines WHERE company_file = ? AND txn_type = ? "
                             "AND txn_id = ?", (company_file, txn_type, txn_id))
                conn.executemany(line_sql, [
                    (company_file, txn_type, txn_id, i, *[ln.get(c) for c in self.LINE_COLS])
                    for i, ln in enumerate(lines, start=1)
                ])
                n += 1
        return n

    def txn_ids(self, company_file: str, txn_type: str) -> set[str]:
        with self.connect() as conn:
            return {r[0] for r in conn.execute(
                "SELECT txn_id FROM transactions WHERE company_file = ? AND txn_type = ?",
                (company_file, txn_type))}

    def delete_transactions(self, company_file: str, pairs: list[tuple[str, str]]) -> int:
        """Delete (txn_type, txn_id) pairs and their lines."""
        with self.connect() as conn:
            for table in ("transaction_lines", "transactions"):
                conn.executemany(
                    f"DELETE FROM {table} WHERE company_file = ? AND txn_type = ? AND txn_id = ?",
                    [(company_file, t, i) for t, i in pairs])
        return len(pairs)

    def txn_date_range(self, company_file: str) -> tuple[str | None, str | None]:
        with self.connect() as conn:
            row = conn.execute("SELECT MIN(txn_date), MAX(txn_date) FROM transactions "
                               "WHERE company_file = ? AND txn_date IS NOT NULL",
                               (company_file,)).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def txn_counts(self, company_file: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.txn_type, COUNT(*) AS records, MIN(t.txn_date) AS first_date, "
                "MAX(t.txn_date) AS last_date, s.last_synced_at, s.last_mode, s.records_last_run "
                "FROM transactions t LEFT JOIN sync_state s ON s.company_file = t.company_file "
                "AND s.entity = 'txn:' || t.txn_type WHERE t.company_file = ? "
                "GROUP BY t.txn_type ORDER BY t.txn_type", (company_file,)).fetchall()
        return [dict(r) for r in rows]

    # ---- profit & loss report rows --------------------------------------------------
    def replace_pl_period(self, company_file: str, period_start: str, period_end: str,
                          rows: list[dict], basis: str | None) -> None:
        stamp = now_utc()
        with self.connect() as conn:
            conn.execute("DELETE FROM pl_lines WHERE company_file = ? AND period_start = ?",
                         (company_file, period_start))
            conn.executemany(
                "INSERT INTO pl_lines (company_file, period_start, period_end, row_no, row_kind, "
                "label, section, amount, basis, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(company_file, period_start, period_end, i, r["row_kind"], r.get("label"),
                  r.get("section"), r.get("amount"), basis, stamp)
                 for i, r in enumerate(rows, start=1)])

    def pl_active_years(self, company_file: str) -> list[int]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT substr(period_start, 1, 4) FROM pl_lines WHERE company_file = ? "
                "AND row_kind NOT IN ('TextRow', 'NoActivity') AND amount IS NOT NULL "
                "AND CAST(amount AS REAL) != 0 ORDER BY 1", (company_file,)).fetchall()
        return [int(r[0]) for r in rows]

    def replace_bs(self, company_file: str, as_of: str, rows: list[dict], basis: str | None) -> None:
        stamp = now_utc()
        with self.connect() as conn:
            conn.execute("DELETE FROM bs_lines WHERE company_file = ? AND as_of = ?",
                         (company_file, as_of))
            conn.executemany(
                "INSERT INTO bs_lines (company_file, as_of, row_no, row_kind, label, amount, basis, "
                "synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(company_file, as_of, i, r["row_kind"], r.get("label"), r.get("amount"), basis, stamp)
                 for i, r in enumerate(rows, start=1)])

    def replace_vendor_expense_year(self, company_file: str, year: int, rows: list[dict]) -> None:
        stamp = now_utc()
        with self.connect() as conn:
            conn.execute("DELETE FROM vendor_expense_years WHERE company_file = ? AND year = ?",
                         (company_file, year))
            conn.executemany(
                "INSERT INTO vendor_expense_years (company_file, year, row_no, row_kind, label, "
                "amount, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(company_file, year, i, r["row_kind"], r.get("label"), r.get("amount"), stamp)
                 for i, r in enumerate(rows, start=1)])

    def save_report(self, company_file: str, report_key: str, period: str, from_date: str,
                    to_date: str, columns: list[str], rows: list[dict], basis: str | None) -> None:
        import json
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO report_snapshots (company_file, report_key, period, from_date, to_date, "
                "columns_json, rows_json, basis, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(company_file, report_key, period) DO UPDATE SET from_date = excluded.from_date, "
                "to_date = excluded.to_date, columns_json = excluded.columns_json, "
                "rows_json = excluded.rows_json, basis = excluded.basis, synced_at = excluded.synced_at",
                (company_file, report_key, period, from_date, to_date, json.dumps(columns),
                 json.dumps(rows), basis, now_utc()))

    def get_report(self, company_file: str, report_key: str, period: str) -> dict | None:
        import json
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM report_snapshots WHERE company_file = ? AND report_key = ? "
                               "AND period = ?", (company_file, report_key, period)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["columns"] = json.loads(out.pop("columns_json"))
        out["rows"] = json.loads(out.pop("rows_json"))
        return out

    def report_index(self, company_file: str) -> list[dict]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT report_key, period, from_date, to_date, synced_at FROM report_snapshots "
                "WHERE company_file = ? ORDER BY report_key, period", (company_file,))]

    def bs_dates(self, company_file: str) -> list[str]:
        with self.connect() as conn:
            return [r[0] for r in conn.execute(
                "SELECT DISTINCT as_of FROM bs_lines WHERE company_file = ? ORDER BY as_of",
                (company_file,))]

    def pl_periods(self, company_file: str) -> list[str]:
        with self.connect() as conn:
            return [r[0] for r in conn.execute(
                "SELECT DISTINCT period_start FROM pl_lines WHERE company_file = ? "
                "ORDER BY period_start", (company_file,))]

    def record_task_error(self, run_id: int, task: str, message: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO sync_task_errors (run_id, task, message, at) VALUES (?, ?, ?, ?)",
                         (run_id, task, message[:1000], now_utc()))

    def task_errors(self, run_id: int) -> list[dict]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT task, message, at FROM sync_task_errors WHERE run_id = ? ORDER BY id",
                (run_id,)).fetchall()]

    def get_sync_state(self, company_file: str, entity: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM sync_state WHERE company_file = ? AND entity = ?",
                (company_file, entity),
            ).fetchone()
        return dict(row) if row else None

    def save_sync_state(self, company_file: str, entity: str, last_time_modified: str | None,
                        mode: str, records: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO sync_state (company_file, entity, last_time_modified, last_synced_at, "
                "last_mode, records_last_run) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(company_file, entity) DO UPDATE SET "
                "last_time_modified = COALESCE(excluded.last_time_modified, sync_state.last_time_modified), "
                "last_synced_at = excluded.last_synced_at, last_mode = excluded.last_mode, "
                "records_last_run = excluded.records_last_run",
                (company_file, entity, last_time_modified, now_utc(), mode, records),
            )

    # ---- requests this QuickBooks edition doesn't support ------------------------------
    def mark_unsupported(self, company_file: str, key: str) -> None:
        """Remember that QuickBooks refused a request as unsupported (e.g. a US-only
        query in the Canadian edition), so later syncs skip it quietly.
        "Re-read everything" clears this, so it is tried again after an upgrade."""
        self.save_sync_state(company_file, f"unsupported:{key}", None, "unsupported", 0)

    def unsupported(self, company_file: str) -> set[str]:
        with self.connect() as conn:
            return {r[0][len("unsupported:"):] for r in conn.execute(
                "SELECT entity FROM sync_state WHERE company_file = ? AND entity LIKE 'unsupported:%'",
                (company_file,))}

    def reset_sync_state(self) -> None:
        """Forget incremental bookmarks so the next sync re-reads every list."""
        with self.connect() as conn:
            conn.execute("DELETE FROM sync_state")

    def list_counts(self, company_file: str) -> list[dict]:
        out = []
        with self.connect() as conn:
            for table in self.LIST_TABLES:
                total = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE company_file = ?", (company_file,)
                ).fetchone()[0]
                if table == "other_lists":  # three lists share this table, each with its own bookmark
                    state = conn.execute(
                        "SELECT MAX(last_synced_at) AS last_synced_at, MIN(last_mode) AS last_mode, "
                        "SUM(records_last_run) AS records_last_run FROM sync_state "
                        "WHERE company_file = ? AND entity LIKE 'names:%'", (company_file,)).fetchone()
                    state = state if state and state["last_synced_at"] else None
                else:
                    state = conn.execute(
                        "SELECT * FROM sync_state WHERE company_file = ? AND entity = ?",
                        (company_file, table),
                    ).fetchone()
                out.append({"entity": table, "records": total, **(dict(state) if state else {})})
        return out

    def save_raw(self, run_id: int, label: str, status_summary: str, xml: str | None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO raw_responses (run_id, label, received_at, status_summary, xml) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, label, now_utc(), status_summary, xml),
            )

    # ---- reads for the status page ----------------------------------------
    def recent_runs(self, limit: int = 10) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def companies(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT c.*, h.product_name, h.major_version, h.minor_version, "
                "h.country AS host_country, h.supported_qbxml_versions, h.qb_file_mode "
                "FROM company c LEFT JOIN qb_host h USING (company_file) "
                "ORDER BY c.updated_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def last_success(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(finished_at) AS t FROM sync_runs WHERE status IN ('success', 'partial')"
            ).fetchone()
        return row["t"] if row else None
