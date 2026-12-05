"""The only things the AI is allowed to do: call these read-only functions.

Every tool:
  * reads from our local SQLite copy of QuickBooks data (never QuickBooks itself),
  * validates its arguments against the declared schema (unknown or out-of-range
    arguments are rejected),
  * does all arithmetic in Python with Decimal, so the AI explains numbers
    rather than calculating them,
  * never adds amounts in different currencies together,
  * trims long text fields, because names and descriptions come from
    QuickBooks and must be treated as untrusted data.
"""
from __future__ import annotations

import json

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from ..db import Database

HOME = "home currency"
MAX_TEXT = 200

ACCOUNT_TYPES = [
    "AccountsPayable", "AccountsReceivable", "Bank", "CostOfGoodsSold", "CreditCard",
    "Equity", "Expense", "FixedAsset", "Income", "LongTermLiability", "NonPosting",
    "OtherAsset", "OtherCurrentAsset", "OtherCurrentLiability", "OtherExpense", "OtherIncome",
]
BALANCE_SHEET_TYPES = [
    "Bank", "AccountsReceivable", "OtherCurrentAsset", "FixedAsset", "OtherAsset",
    "AccountsPayable", "CreditCard", "OtherCurrentLiability", "LongTermLiability", "Equity",
]


class ToolError(ValueError):
    """Bad arguments or missing data; the message is shown to the AI."""


@dataclass
class Param:
    name: str
    type: str  # string | integer | number | boolean
    description: str
    required: bool = False
    default: Any = None
    enum: list[str] | None = None
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None
    items_type: str | None = None   # for type "array": "string" or "number"
    max_items: int | None = None


@dataclass
class Tool:
    name: str
    description: str
    func: Callable[..., dict]
    params: list[Param] = field(default_factory=list)


# ---- argument validation ----------------------------------------------------

def validate_args(tool: Tool, args: dict | None) -> dict:
    args = dict(args or {})
    known = {p.name for p in tool.params}
    unknown = set(args) - known
    if unknown:
        raise ToolError(f"Unknown argument(s) for {tool.name}: {sorted(unknown)}")
    clean: dict[str, Any] = {}
    for p in tool.params:
        value = args.get(p.name)
        if value is None:
            if p.required:
                raise ToolError(f"{p.name} is required")
            clean[p.name] = p.default
            continue
        if p.type == "string":
            if not isinstance(value, str):
                raise ToolError(f"{p.name} must be text")
            value = value.strip()
            if p.max_length and len(value) > p.max_length:
                raise ToolError(f"{p.name} is too long (max {p.max_length} characters)")
            if p.enum and value not in p.enum:
                raise ToolError(f"{p.name} must be one of {p.enum}")
        elif p.type == "integer":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
                raise ToolError(f"{p.name} must be a whole number")
            value = int(value)
        elif p.type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ToolError(f"{p.name} must be a number")
        elif p.type == "boolean":
            if not isinstance(value, bool):
                raise ToolError(f"{p.name} must be true or false")
        elif p.type == "array":
            if not isinstance(value, list):
                raise ToolError(f"{p.name} must be a list")
            if p.max_items and len(value) > p.max_items:
                raise ToolError(f"{p.name} can have at most {p.max_items} entries")
            for v in value:
                if p.items_type == "number" and (isinstance(v, bool) or not isinstance(v, (int, float))):
                    raise ToolError(f"{p.name} must contain only numbers")
                if p.items_type == "string" and not isinstance(v, str):
                    raise ToolError(f"{p.name} must contain only text")
            if p.items_type == "string":
                value = [v.strip()[:60] for v in value]
        if p.type in ("integer", "number"):
            if p.minimum is not None and value < p.minimum:
                raise ToolError(f"{p.name} must be at least {p.minimum}")
            if p.maximum is not None and value > p.maximum:
                raise ToolError(f"{p.name} must be at most {p.maximum}")
        clean[p.name] = value
    return clean


# ---- helpers ------------------------------------------------------------------

def _dec(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError):
        return None


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value.quantize(Decimal('0.01')):.2f}"


def _text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
    return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "…"


def _clean_rows(rows: list[dict]) -> list[dict]:
    return [{k: _text(v) for k, v in r.items()} for r in rows]


def _active_clause(include_inactive: bool) -> str:
    return "" if include_inactive else " AND COALESCE(is_active, 'true') = 'true'"


class ToolContext:
    def __init__(self, db: Database, company_file: str | None = None):
        self.db = db
        self.company_file = company_file

    def company(self) -> dict:
        """The company file the user picked (or the most recently synced one)."""
        companies = self.db.companies()
        if not companies:
            raise ToolError("No QuickBooks data has been synced yet. Run the Web Connector first.")
        if self.company_file:
            for c in companies:
                if c["company_file"] == self.company_file:
                    return c
            raise ToolError("The selected company file has no synced data. Pick another company.")
        return companies[0]

    def as_of(self, company_file: str, entity: str) -> str | None:
        state = self.db.get_sync_state(company_file, entity)
        return state["last_synced_at"] if state else None

    def query(self, sql: str, params: tuple) -> list[dict]:
        with self.db.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _totals_by_currency(rows: list[dict], amount_key: str) -> list[dict]:
    totals: dict[str, dict] = {}
    for r in rows:
        amount = _dec(r.get(amount_key))
        if amount is None:
            continue
        cur = r.get("currency") or HOME
        t = totals.setdefault(cur, {"currency": cur, "owed_total": Decimal(0), "owed_count": 0,
                                    "credit_total": Decimal(0), "credit_count": 0})
        if amount > 0:
            t["owed_total"] += amount
            t["owed_count"] += 1
        elif amount < 0:
            t["credit_total"] += amount
            t["credit_count"] += 1
    return [
        {**t, "owed_total": _money(t["owed_total"]), "credit_total": _money(t["credit_total"])}
        for t in totals.values()
    ]


# ---- tool implementations ---------------------------------------------------

def get_company_overview(ctx: ToolContext) -> dict:
    c = ctx.company()
    counts = ctx.db.list_counts(c["company_file"])
    return {
        "company": _clean_rows([{
            "company_name": c["company_name"], "legal_name": c["legal_name"],
            "city": c["city"], "province": c["province"], "country": c["country"],
            "is_sample_company": c["is_sample_company"],
            "quickbooks_product": c["product_name"], "quickbooks_country": c["host_country"],
        }])[0],
        "last_successful_sync_utc": ctx.db.last_success(),
        "rows": [{"list": x["entity"], "records": x["records"],
                  "last_synced_utc": x.get("last_synced_at")} for x in counts]
                + [{"list": f"transactions: {x['txn_type']}", "records": x["records"],
                    "last_synced_utc": x.get("last_synced_at")}
                   for x in ctx.db.txn_counts(c["company_file"])],
        "available_data": ["company info", "chart of accounts with balance-sheet balances",
                           "customers and jobs with open balances", "vendors with open balances",
                           "transactions with lines (invoices, sales receipts, credit memos, "
                           "customer payments, bills, vendor credits, cheques, credit card "
                           "charges, bill payments, journal entries)",
                           "QuickBooks Profit & Loss report by month", "items with quantities and costs",
                           "sales reps and the rep on each sales document", "jobs with status and dates",
                           "tax codes, tax items with rates and agencies, tax payable balances",
                           "QuickBooks reports: " + ", ".join(REPORT_KEYS)],
        "not_yet_available": ["deposits, credit card credits, inventory adjustments, estimates and "
                              "sales/purchase orders as individual transactions",
                              "budgets", "payroll detail", "cash-flow forecasts"],
    }


def get_customer_balances(ctx: ToolContext, min_balance: float, limit: int, include_inactive: bool) -> dict:
    c = ctx.company()
    rows = ctx.query(
        "SELECT full_name, name, total_balance, balance, currency, city, province, terms, is_active "
        "FROM customers WHERE company_file = ? AND COALESCE(sublevel, 0) = 0"
        + _active_clause(include_inactive),
        (c["company_file"],),
    )
    threshold = Decimal(str(min_balance))
    owing = [r for r in rows if (_dec(r["total_balance"]) or Decimal(0)) >= threshold and
             (_dec(r["total_balance"]) or Decimal(0)) > 0]
    owing.sort(key=lambda r: _dec(r["total_balance"]) or Decimal(0), reverse=True)
    return {
        "as_of_utc": ctx.as_of(c["company_file"], "customers"),
        "note": "Balance includes the customer's jobs (QuickBooks TotalBalance) and is the open "
                "receivable as of the last sync. Totals cover all top-level customers"
                + ("" if include_inactive else " that are active") + ", per currency.",
        "totals": _totals_by_currency(rows, "total_balance"),
        "customers_matching": len(owing),
        "rows": _clean_rows([{
            "customer": r["full_name"] or r["name"],
            "balance_incl_jobs": _money(_dec(r["total_balance"])),
            "currency": r["currency"] or HOME,
            "city": r["city"], "province": r["province"], "terms": r["terms"],
        } for r in owing[:limit]]),
    }


def get_vendor_balances(ctx: ToolContext, min_balance: float, limit: int, include_inactive: bool) -> dict:
    c = ctx.company()
    rows = ctx.query(
        "SELECT name, balance, currency, city, province, terms, vendor_type, is_active "
        "FROM vendors WHERE company_file = ?" + _active_clause(include_inactive),
        (c["company_file"],),
    )
    threshold = Decimal(str(min_balance))
    owing = [r for r in rows if (_dec(r["balance"]) or Decimal(0)) >= threshold and
             (_dec(r["balance"]) or Decimal(0)) > 0]
    owing.sort(key=lambda r: _dec(r["balance"]) or Decimal(0), reverse=True)
    return {
        "as_of_utc": ctx.as_of(c["company_file"], "vendors"),
        "note": "Balance is what the company owes the vendor (open payables) as of the last sync.",
        "totals": _totals_by_currency(rows, "balance"),
        "vendors_matching": len(owing),
        "rows": _clean_rows([{
            "vendor": r["name"], "balance_owed": _money(_dec(r["balance"])),
            "currency": r["currency"] or HOME, "vendor_type": r["vendor_type"],
            "city": r["city"], "province": r["province"], "terms": r["terms"],
        } for r in owing[:limit]]),
    }


def get_account_balances(ctx: ToolContext, account_type: str | None, include_inactive: bool) -> dict:
    c = ctx.company()
    types = [account_type] if account_type else BALANCE_SHEET_TYPES
    placeholders = ", ".join("?" for _ in types)
    rows = ctx.query(
        "SELECT full_name, account_number, account_type, balance, currency, sublevel, is_active "
        f"FROM accounts WHERE company_file = ? AND account_type IN ({placeholders})"
        + _active_clause(include_inactive) + " ORDER BY account_type, full_name",
        (c["company_file"], *types),
    )
    totals: dict[tuple[str, str], Decimal] = {}
    for r in rows:
        amount = _dec(r["balance"])
        if amount is None:
            continue
        key = (r["account_type"], r["currency"] or HOME)
        totals[key] = totals.get(key, Decimal(0)) + amount  # own balance only: no double counting
    return {
        "as_of_utc": ctx.as_of(c["company_file"], "accounts"),
        "note": "Balance-sheet accounts only, using each account's own balance as stored on "
                "the account (sub-accounts listed separately, not rolled up). 'currency' is the "
                "account's currency setting. For a balance sheet, totals or equity (net income, "
                "retained earnings) use get_balance_sheet, QuickBooks' own report in home "
                "currency.",
        "totals_by_type": [{"account_type": k[0], "currency": k[1], "total": _money(v)}
                           for k, v in totals.items()],
        "rows": _clean_rows([{
            "account": r["full_name"], "number": r["account_number"], "type": r["account_type"],
            "balance": _money(_dec(r["balance"])), "currency": r["currency"] or HOME,
        } for r in rows]),
    }


def search_contacts(ctx: ToolContext, kind: str, name_contains: str | None, city: str | None,
                    province: str | None, include_inactive: bool, limit: int) -> dict:
    c = ctx.company()
    table = "customers" if kind == "customer" else "vendors"
    name_col = "full_name" if table == "customers" else "name"
    balance_col = "total_balance" if table == "customers" else "balance"
    sql = (f"SELECT {name_col} AS name, company_name, city, province, phone, email, "
           f"{balance_col} AS balance, currency, is_active FROM {table} WHERE company_file = ?"
           + _active_clause(include_inactive))
    params: list[Any] = [c["company_file"]]
    if name_contains:
        sql += f" AND (instr(lower({name_col}), lower(?)) > 0 OR instr(lower(COALESCE(company_name,'')), lower(?)) > 0)"
        params += [name_contains, name_contains]
    if city:
        sql += " AND lower(COALESCE(city,'')) = lower(?)"
        params.append(city)
    if province:
        sql += " AND lower(COALESCE(province,'')) = lower(?)"
        params.append(province)
    sql += f" ORDER BY {name_col}"
    rows = ctx.query(sql, tuple(params))
    return {
        "as_of_utc": ctx.as_of(c["company_file"], table),
        "matches": len(rows),
        "rows": _clean_rows([{
            "name": r["name"], "company": r["company_name"], "city": r["city"],
            "province": r["province"], "phone": r["phone"], "email": r["email"],
            "balance": _money(_dec(r["balance"])), "currency": r["currency"] or HOME,
            "active": r["is_active"],
        } for r in rows[:limit]]),
    }


def list_accounts(ctx: ToolContext, account_type: str | None, include_inactive: bool) -> dict:
    c = ctx.company()
    sql = ("SELECT full_name, account_number, account_type, special_account_type, description, "
           "is_active FROM accounts WHERE company_file = ?" + _active_clause(include_inactive))
    params: list[Any] = [c["company_file"]]
    if account_type:
        sql += " AND account_type = ?"
        params.append(account_type)
    rows = ctx.query(sql + " ORDER BY account_type, full_name", tuple(params))
    cap = 150
    return {
        "as_of_utc": ctx.as_of(c["company_file"], "accounts"),
        "accounts_matching": len(rows),
        "truncated": len(rows) > cap,
        "rows": _clean_rows([{
            "account": r["full_name"], "number": r["account_number"], "type": r["account_type"],
            "special_type": r["special_account_type"], "description": r["description"],
            "active": r["is_active"],
        } for r in rows[:cap]]),
    }




# ---- Milestone 3: transactions and Profit & Loss ---------------------------------

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
SPEND_TYPES = ("Bill", "Check", "CreditCardCharge")
SALES_TYPES = ("Invoice", "SalesReceipt")
PL_SECTIONS = ("Income", "CostOfGoodsSold", "Expense", "OtherIncome", "OtherExpense")


def _date_arg(value: str | None, name: str) -> date | None:
    if value is None:
        return None
    if not _DATE_RE.match(value):
        raise ToolError(f"{name} must be a date like 2026-03-31")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(f"{name} is not a real date") from exc


def _range(from_date: str | None, to_date: str | None, ctx: ToolContext, company_file: str,
           max_days: int = 36600) -> tuple[date, date]:
    first, last = ctx.db.txn_date_range(company_file)
    if not last:
        raise ToolError("No transactions have been synced yet.")
    start = _date_arg(from_date, "from_date") or date.fromisoformat(first[:10])
    end = _date_arg(to_date, "to_date") or date.fromisoformat(last[:10])
    if start > end:
        raise ToolError("from_date must be on or before to_date")
    if (end - start).days > max_days:
        raise ToolError(f"Date range is too long (max {max_days} days)")
    return start, end


def _month_arg(value: str, name: str) -> date:
    if not _MONTH_RE.match(value or ""):
        raise ToolError(f"{name} must be a month like 2026-03")
    year, month = int(value[:4]), int(value[5:])
    if not 1 <= month <= 12:
        raise ToolError(f"{name} has an invalid month")
    return date(year, month, 1)


def _months_between(a: date, b: date) -> list[str]:
    out, y, m = [], a.year, a.month
    while (y, m) <= (b.year, b.month):
        out.append(f"{y:04d}-{m:02d}-01")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _sum_by_currency(rows: list[dict], key_fn, amount_fn) -> dict:
    groups: dict[tuple, dict] = {}
    for r in rows:
        amount = amount_fn(r)
        if amount is None:
            continue
        cur = r.get("currency") or HOME
        key = (key_fn(r), cur)
        g = groups.setdefault(key, {"total": Decimal(0), "count": 0})
        g["total"] += amount
        g["count"] += 1
    return groups


def get_data_coverage(ctx: ToolContext) -> dict:
    c = ctx.company()
    first, last = ctx.db.txn_date_range(c["company_file"])
    months = ctx.db.pl_periods(c["company_file"])
    by_month = _pl_rows(ctx, c["company_file"], months)
    active = [m[:7] for m in months if any(
        r["row_kind"] != "TextRow" and (_dec(r["amount"]) or Decimal(0)) != 0 for r in by_month.get(m, []))]
    return {
        "today_real_date": date.today().isoformat(),
        "quickbooks_reports_stored": sorted({f"{x['report_key']} ({x['period']})"
                                             for x in ctx.db.report_index(c["company_file"])}),
        "items_stored": ctx.query("SELECT COUNT(*) AS n FROM items WHERE company_file = ?",
                                  (c["company_file"],))[0]["n"],
        "profit_and_loss_months_with_activity": active,
        "transactions_first_date": first,
        "transactions_last_date": last,
        "profit_and_loss_checked_range": (f"{months[0][:7]} to {months[-1][:7]}" if months else None),
        "profit_and_loss_years_with_activity": sorted({m[:4] for m in active}),
        "general_ledger": ctx.db.ledger_summary(c["company_file"]),
        "all_time_profit_and_loss_available": bool(ctx.db.get_report(
            c["company_file"], "profit_and_loss_all_time", "all")),
        "note": "The transaction list covers the synced types below. Paycheques have no transaction "
                "list in QuickBooks' interface for apps; they, and every other posting, are in the General "
                "Ledger (general_ledger above; use query_ledger). "
                "profit_and_loss_months_with_activity comes from QuickBooks' own P&L and includes "
                "ALL activity; months in the checked range but not listed had no activity. Use "
                "it, not the transaction dates, to say which periods have data. For all-time totals "
                "use get_profit_and_loss_all_time. "
                "Sample company files often have dates that do not match today's date; say "
                "which dates you used.",
        "rows": _clean_rows([{
            "transaction_type": x["txn_type"], "records": x["records"],
            "first_date": x["first_date"], "last_date": x["last_date"],
        } for x in ctx.db.txn_counts(c["company_file"])]),
    }


_SECTION_TOTAL_LABELS = {
    "income": "Income",
    "cost of goods sold": "CostOfGoodsSold", "cogs": "CostOfGoodsSold", "cost of sales": "CostOfGoodsSold",
    "expense": "Expense", "expenses": "Expense",
    "other income": "OtherIncome",
    "other expense": "OtherExpense", "other expenses": "OtherExpense",
}
_SUMMARY_PREFIXES = ("total ", "gross profit", "net ordinary income", "net other income", "net income")


def _month_breakdown(rows: list[dict]) -> dict:
    """Read one month of QuickBooks P&L rows.

    Section totals come from QuickBooks' own "Total Income", "Total Expense"...
    lines, so every amount QuickBooks counted is included even when a line is
    reported in an unusual shape (e.g. a parent account shown as one summary
    line). Account lines are every row that is not a total/summary line. If the
    account lines don't add up to QuickBooks' section total, the difference is
    shown as "(not itemised in report)" rather than silently dropped.
    """
    qb_section: dict[str, Decimal] = {}
    itemised: dict[str, Decimal] = {s: Decimal(0) for s in PL_SECTIONS}
    accounts: dict[tuple[str, str], Decimal] = {}
    unplaced = Decimal(0)
    qb_net = None
    for r in rows:
        if r["row_kind"] == "TextRow":
            continue
        amount = _dec(r["amount"])
        if amount is None:
            continue
        label = (r["label"] or "").strip()
        low = label.lower()
        if low == "net income":
            qb_net = amount
            continue
        if low.startswith("total "):
            section = _SECTION_TOTAL_LABELS.get(low[6:].strip())
            if section and r["row_kind"] == "TotalRow":
                qb_section[section] = amount
            continue
        if low.startswith(_SUMMARY_PREFIXES):
            continue
        if r["section"] in itemised:  # an account line (DataRow, or a one-line parent account)
            itemised[r["section"]] += amount
            key = (r["section"], label or "?")
            accounts[key] = accounts.get(key, Decimal(0)) + amount
        else:
            unplaced += amount
    sections = {s: qb_section.get(s, itemised[s]) for s in PL_SECTIONS}
    for s in PL_SECTIONS:
        gap = sections[s] - itemised[s]
        if gap:
            key = (s, "(not itemised in report)")
            accounts[key] = accounts.get(key, Decimal(0)) + gap
    computed = (sections["Income"] - sections["CostOfGoodsSold"] - sections["Expense"]
                + sections["OtherIncome"] - sections["OtherExpense"])
    return {"sections": sections, "accounts": accounts, "qb_net": qb_net,
            "computed_net": computed, "unplaced": unplaced}


def _format_summary(sections: dict, net: Decimal, qb_net: Decimal | None, computed: Decimal,
                    unplaced: Decimal) -> dict:
    out = {
        "income": _money(sections["Income"]),
        "cost_of_goods_sold": _money(sections["CostOfGoodsSold"]),
        "gross_profit": _money(sections["Income"] - sections["CostOfGoodsSold"]),
        "expenses": _money(sections["Expense"]),
        "other_income": _money(sections["OtherIncome"]),
        "other_expense": _money(sections["OtherExpense"]),
        "net_income": _money(net),
    }
    if qb_net is not None:
        out["matches_quickbooks"] = abs(computed - qb_net) < Decimal("0.01")
        if not out["matches_quickbooks"]:
            out["warning"] = (f"Section totals give {_money(computed)} but QuickBooks reports net "
                              f"income of {_money(qb_net)}. net_income shows QuickBooks' figure; "
                              "the section split may be incomplete.")
    if unplaced:
        out["amount_outside_known_sections"] = _money(unplaced)
    return out


def _pl_month_summary(rows: list[dict]) -> dict:
    b = _month_breakdown(rows)
    net = b["qb_net"] if b["qb_net"] is not None else b["computed_net"]
    return _format_summary(b["sections"], net, b["qb_net"], b["computed_net"], b["unplaced"])


def _pl_rows(ctx: ToolContext, company_file: str, months: list[str]) -> dict[str, list[dict]]:
    if not months:
        return {}
    placeholders = ", ".join("?" for _ in months)
    rows = ctx.query(
        "SELECT period_start, row_no, row_kind, label, section, amount FROM pl_lines "
        f"WHERE company_file = ? AND period_start IN ({placeholders}) ORDER BY period_start, row_no",
        (company_file, *months))
    by_month: dict[str, list[dict]] = {}
    for r in rows:
        by_month.setdefault(r["period_start"], []).append(r)
    return by_month


def _account_totals(month_rows: list[list[dict]]) -> dict[tuple[str, str], Decimal]:
    totals: dict[tuple[str, str], Decimal] = {}
    for rows in month_rows:
        for key, amount in _month_breakdown(rows)["accounts"].items():
            totals[key] = totals.get(key, Decimal(0)) + amount
    return totals


def _month_ranges(months: list[str]) -> list[str]:
    """['2013-01', '2013-02', '2013-03', '2015-06'] -> ['2013-01 to 2013-03', '2015-06']"""
    out: list[list[str]] = []
    for m in months:
        y, mo = int(m[:4]), int(m[5:7])
        if out:
            py, pm = int(out[-1][1][:4]), int(out[-1][1][5:7])
            if (py * 12 + pm) + 1 == y * 12 + mo:
                out[-1][1] = m
                continue
        out.append([m, m])
    return [a if a == b else f"{a} to {b}" for a, b in out]


def get_profit_and_loss(ctx: ToolContext, from_month: str, to_month: str) -> dict:
    c = ctx.company()
    a, b = _month_arg(from_month, "from_month"), _month_arg(to_month, "to_month")
    if a > b:
        raise ToolError("from_month must be on or before to_month")
    months = _months_between(a, b)
    if len(months) > 600:
        raise ToolError("At most 600 months (50 years) at a time; for everything use "
                        "get_profit_and_loss_all_time")
    by_month = _pl_rows(ctx, c["company_file"], months)
    available = [m for m in months if m in by_month]

    def no_activity(m: str) -> bool:
        return all(r["row_kind"] == "NoActivity" for r in by_month[m])

    def summarise(group: list[str]) -> dict:
        sections = {sec: Decimal(0) for sec in PL_SECTIONS}
        net = computed = unplaced = Decimal(0)
        all_match = True
        for m in group:
            b = _month_breakdown(by_month[m])
            for sec in PL_SECTIONS:
                sections[sec] += b["sections"][sec]
            net += b["qb_net"] if b["qb_net"] is not None else b["computed_net"]
            computed += b["computed_net"]
            unplaced += b["unplaced"]
            if b["qb_net"] is not None and abs(b["computed_net"] - b["qb_net"]) >= Decimal("0.01"):
                all_match = False
        out = _format_summary(sections, net, None, computed, unplaced)
        out["matches_quickbooks"] = all_match
        return out

    if len(months) <= 24:
        rows = [{"month": m[:7], **_pl_month_summary(by_month[m])} for m in available]
        grouping = "month"
    else:  # long ranges: one row per calendar year keeps the answer readable
        years = sorted({m[:4] for m in available})
        rows = [{"year": y, **summarise([m for m in available if m.startswith(y)])} for y in years]
        grouping = "year"
    totals = summarise(available)
    accounts = _account_totals([by_month[m] for m in available])
    top = sorted(accounts.items(), key=lambda kv: abs(kv[1]), reverse=True)[:15]
    return {
        "source": "QuickBooks Profit & Loss report, one report per month, company's default "
                  "report basis (normally accrual). Section totals and net income are "
                  "QuickBooks' own figures, added up in Python; matches_quickbooks checks the "
                  "sections against QuickBooks' Net Income line.",
        "covers": f"whole calendar months {months[0][:7]} to {months[-1][:7]}",
        "answer_with": "totals_for_range is the total for the whole requested range",
        "rows_are_per": grouping,
        "months_with_no_activity_in_quickbooks": [m[:7] for m in available if no_activity(m)],
        "months_not_synced": _month_ranges([m[:7] for m in months if m not in by_month]),
        "rows": rows,
        "totals_for_range": totals,
        "largest_accounts_for_range": [
            {"section": k[0], "account": _text(k[1]), "amount": _money(v)} for k, v in top],
    }


def get_profit_and_loss_all_time(ctx: ToolContext) -> dict:
    """QuickBooks' own "All Transactions" Profit & Loss: every date ever entered."""
    c = ctx.company()
    snap = ctx.db.get_report(c["company_file"], "profit_and_loss_all_time", "all")
    if not snap:
        raise ToolError("The all-time Profit & Loss report has not been synced yet. Ask the user to run "
                        "a sync (Web Connector > Update Selected); until then say the all-time total is "
                        "not available, and do not add up a date range instead.")
    rows = snap["rows"]
    b = _month_breakdown(rows)
    net = b["qb_net"] if b["qb_net"] is not None else b["computed_net"]
    summary = _format_summary(b["sections"], net, b["qb_net"], b["computed_net"], b["unplaced"])
    top = sorted(b["accounts"].items(), key=lambda kv: abs(kv[1]), reverse=True)[:20]
    # How much of the all-time total sits in months this app stores monthly reports for.
    months = ctx.db.pl_periods(c["company_file"])
    by_month = _pl_rows(ctx, c["company_file"], months)
    stored_net = sum(((lambda x: x["qb_net"] if x["qb_net"] is not None else x["computed_net"])(
        _month_breakdown(r)) for r in by_month.values()), Decimal(0))
    active = sorted({m[:4] for m in months if any(
        r["row_kind"] != "TextRow" and (_dec(r["amount"]) or Decimal(0)) != 0 for r in by_month.get(m, []))})
    outside = net - stored_net
    return {
        "source": "QuickBooks Profit & Loss report for ALL dates (the same as QuickBooks' "
                  "'All Transactions' P&L), company's default report basis. These are QuickBooks' own totals.",
        "synced_at": snap.get("synced_at"),
        "answer_with": "totals_all_time is the all-time answer. Do not replace it with a sum of months or "
                       "with the synced transaction dates.",
        "totals_all_time": summary,
        "largest_accounts_all_time": [
            {"section": k[0], "account": _text(k[1]), "amount": _money(v)} for k, v in top],
        "years_with_monthly_detail": active,
        "net_income_outside_monthly_detail": _money(outside),
        "note": ("All activity is also available month by month." if abs(outside) < Decimal("0.01") else
                 "Part of the all-time total falls in months that are not stored month by month "
                 "(older than the newest 240 months with activity, or not found yet); the all-time "
                 "totals still include it."),
    }


def compare_periods(ctx: ToolContext, current_from: str, current_to: str,
                    previous_from: str, previous_to: str) -> dict:
    c = ctx.company()

    def load(f: str, t: str, label: str) -> tuple[list[str], dict]:
        a, b = _month_arg(f, f"{label}_from"), _month_arg(t, f"{label}_to")
        if a > b:
            raise ToolError(f"{label}_from must be on or before {label}_to")
        months = _months_between(a, b)
        if len(months) > 24:
            raise ToolError("Each period can be at most 24 months")
        by_month = _pl_rows(ctx, c["company_file"], months)
        missing = [m[:7] for m in months if m not in by_month]
        return missing, _account_totals(list(by_month.values()))

    cur_missing, cur = load(current_from, current_to, "current")
    prev_missing, prev = load(previous_from, previous_to, "previous")

    def section_total(d: dict, section: str) -> Decimal:
        return sum((v for (s, _), v in d.items() if s == section), Decimal(0))

    def pct(new: Decimal, old: Decimal) -> str | None:
        if old == 0:
            return None
        return f"{((new - old) / abs(old) * 100).quantize(Decimal('0.1'))}%"

    sections = []
    for s in PL_SECTIONS:
        new, old = section_total(cur, s), section_total(prev, s)
        if new or old:
            sections.append({"section": s, "current": _money(new), "previous": _money(old),
                             "change": _money(new - old), "change_pct": pct(new, old)})
    changes = []
    for key in set(cur) | set(prev):
        new, old = cur.get(key, Decimal(0)), prev.get(key, Decimal(0))
        if new != old:
            changes.append((abs(new - old), key, new, old))
    changes.sort(reverse=True)
    return {
        "source": "QuickBooks Profit & Loss report lines, summed per period in Python.",
        "current_period": f"{current_from} to {current_to}",
        "previous_period": f"{previous_from} to {previous_to}",
        "months_without_data": {"current": cur_missing, "previous": prev_missing},
        "totals_by_section": sections,
        "rows": [{"section": k[0], "account": _text(k[1]), "current": _money(n),
                  "previous": _money(o), "change": _money(n - o), "change_pct": pct(n, o)}
                 for _, k, n, o in changes[:20]],
    }


def get_spending_by_vendor(ctx: ToolContext, from_date: str | None, to_date: str | None,
                           limit: int) -> dict:
    c = ctx.company()
    start, end = _range(from_date, to_date, ctx, c["company_file"])
    rows = ctx.query(
        "SELECT txn_type, entity_name, total_amount, currency FROM transactions "
        "WHERE company_file = ? AND txn_date BETWEEN ? AND ? "
        "AND txn_type IN ('Bill', 'Check', 'CreditCardCharge', 'VendorCredit')",
        (c["company_file"], start.isoformat(), end.isoformat()))
    vendors = {r["name"] for r in ctx.query(
        "SELECT name FROM vendors WHERE company_file = ?", (c["company_file"],))}

    def signed(r):
        amount = _dec(r["total_amount"])
        if amount is None:
            return None
        return -amount if r["txn_type"] == "VendorCredit" else amount

    groups = _sum_by_currency(rows, lambda r: r["entity_name"] or "(no payee)", signed)
    ranked = sorted(groups.items(), key=lambda kv: kv[1]["total"], reverse=True)
    totals = _sum_by_currency(rows, lambda r: "all", signed)
    return {
        "period": f"{start} to {end}",
        "note": "Spending = bills + cheques + credit card charges, minus vendor credits, by "
                "payee, including any sales tax on them. Bill payments are excluded so bills "
                "are not counted twice. Payees that are not in the vendor list (e.g. employees "
                "or other names) are marked.",
        "totals": [{"currency": k[1], "total": _money(v["total"]), "transactions": v["count"]}
                   for k, v in totals.items()],
        "rows": _clean_rows([{
            "payee": k[0], "spent": _money(v["total"]), "currency": k[1],
            "transactions": v["count"], "in_vendor_list": k[0] in vendors,
        } for k, v in ranked[:limit]]),
    }


EXPENSE_ACCOUNT_TYPES = ("Expense", "CostOfGoodsSold", "OtherExpense")


def _norm_name(value: str) -> str:
    """Lower-case letters and digits only, so "Utility Corps", "utility-corp" and
    "Jesse's" vs "Jesses" compare sensibly."""
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _name_matches(needle: str, name: str) -> bool:
    n, h = _norm_name(needle), _norm_name(name)
    if not n:
        return True
    # substring either way, or the same apart from a trailing plural "s"
    return n in h or (len(h) >= 4 and h in n) or n.rstrip("s") == h.rstrip("s")


def _no_match_error(kind: str, needle: str, names: list[str]) -> ToolError:
    import difflib
    close = difflib.get_close_matches(needle.lower(), [x.lower() for x in names], n=3, cutoff=0.5)
    originals = [next(x for x in names if x.lower() == c) for c in close]
    hint = f" Closest names: {', '.join(originals)}." if originals else ""
    return ToolError(f"No {kind} matches {needle!r}.{hint} Nothing was totalled; ask the user "
                     "which one they mean or retry with the exact name.")


def _qb_vendor_report(ctx: ToolContext, company_file: str, years: list[int]) -> tuple[dict, Decimal | None, list[int]]:
    if not years:
        return {}, None, []
    placeholders = ", ".join("?" for _ in years)
    rows = ctx.query(
        "SELECT year, row_kind, label, amount FROM vendor_expense_years WHERE company_file = ? "
        f"AND year IN ({placeholders})", (company_file, *years))
    found = sorted({r["year"] for r in rows})
    by_vendor: dict[str, Decimal] = {}
    total = Decimal(0) if found else None
    for r in rows:
        amount = _dec(r["amount"])
        label = (r["label"] or "").strip()
        if amount is None or not label:
            continue
        if r["row_kind"] == "DataRow":
            by_vendor[label] = by_vendor.get(label, Decimal(0)) + amount
        elif r["row_kind"] == "TotalRow" and label.lower() == "total":
            total += amount
    return by_vendor, total, found


def get_expenses_by_vendor(ctx: ToolContext, from_date: str | None, to_date: str | None,
                           vendor_contains: str | None, limit: int) -> dict:
    c = ctx.company()
    cf = c["company_file"]
    start, end = _range(from_date, to_date, ctx, cf)
    types = {r["full_name"]: r["account_type"] for r in ctx.query(
        "SELECT full_name, account_type FROM accounts WHERE company_file = ?", (cf,))}
    item_accounts = {r["full_name"]: (r["asset_account"] or r["expense_account"]) for r in ctx.query(
        "SELECT full_name, asset_account, expense_account FROM items WHERE company_file = ?", (cf,))}
    lines = ctx.query(
        "SELECT t.txn_type, t.entity_name AS payee, t.currency, l.line_kind, l.account_name, l.item_name, "
        "l.entity_name AS line_entity, l.amount FROM transaction_lines l JOIN transactions t "
        "ON t.company_file = l.company_file AND t.txn_type = l.txn_type AND t.txn_id = l.txn_id "
        "WHERE t.company_file = ? AND t.txn_date BETWEEN ? AND ? AND t.txn_type IN "
        "('Bill', 'Check', 'CreditCardCharge', 'VendorCredit', 'JournalEntry')",
        (cf, start.isoformat(), end.isoformat()))
    groups: dict[tuple[str, str], dict] = {}

    def group(payee: str, cur: str) -> dict:
        return groups.setdefault((payee, cur), {"expense": Decimal(0), "lines": 0,
                                                "items": Decimal(0), "paid": Decimal(0)})

    for ln in lines:
        amount = _dec(ln["amount"])
        if amount is None:
            continue
        cur = ln["currency"] or HOME
        if ln["txn_type"] == "JournalEntry":
            if not ln["line_entity"] or ln["line_kind"] not in ("debit", "credit"):
                continue
            payee, sign = ln["line_entity"], (1 if ln["line_kind"] == "debit" else -1)
        else:
            payee = ln["payee"] or "(no payee)"
            sign = -1 if ln["txn_type"] == "VendorCredit" else 1
        g = group(payee, cur)
        if ln["line_kind"] in ("expense", "debit", "credit"):
            if types.get(ln["account_name"]) in EXPENSE_ACCOUNT_TYPES:
                g["expense"] += sign * amount
                g["lines"] += 1
        elif ln["line_kind"] == "item":
            account = item_accounts.get(ln["item_name"])
            if account is None:
                g["items"] += sign * amount            # item not known: reported separately
            elif types.get(account) in EXPENSE_ACCOUNT_TYPES:
                g["expense"] += sign * amount          # e.g. a non-inventory item bought as an expense
                g["lines"] += 1
            # else: item posts to an asset (inventory) or other account: not an expense

    for r in ctx.query(
            "SELECT txn_type, entity_name, total_amount, currency FROM transactions WHERE "
            "company_file = ? AND txn_date BETWEEN ? AND ? AND txn_type IN "
            "('Bill', 'Check', 'CreditCardCharge', 'VendorCredit')",
            (cf, start.isoformat(), end.isoformat())):
        amount = _dec(r["total_amount"])
        if amount is not None:
            group(r["entity_name"] or "(no payee)", r["currency"] or HOME)["paid"] += (
                -amount if r["txn_type"] == "VendorCredit" else amount)

    # QuickBooks cross-check: possible for "all time" or exact whole calendar years.
    all_time = from_date is None and to_date is None
    whole_years = (start.month, start.day, end.month, end.day) == (1, 1, 12, 31)
    check_years: list[int] = []
    if all_time:
        check_years = [r["year"] for r in ctx.query(
            "SELECT DISTINCT year FROM vendor_expense_years WHERE company_file = ?", (cf,))]
    elif whole_years:
        check_years = list(range(start.year, end.year + 1))
    qb, qb_total, years_found = _qb_vendor_report(ctx, cf, check_years)
    can_check = bool(years_found) and (all_time or years_found == check_years)

    needle = (vendor_contains or "").strip()
    if needle and not any(_name_matches(needle, p) for (p, _) in groups) \
            and not any(_name_matches(needle, n) for n in qb):
        raise _no_match_error("vendor", needle, sorted({p for (p, _) in groups} | set(qb)))
    rows = []
    for (payee, cur), g in groups.items():
        if needle and not _name_matches(needle, payee):
            continue
        if not (g["expense"] or g["paid"] or g["items"]):
            continue
        row = {"vendor": payee, "expenses_excl_tax": _money(g["expense"]), "currency": cur,
               "expense_lines": g["lines"],
               "other_amounts_paid": _money(g["paid"] - g["expense"] - g["items"])}
        if g["items"]:
            row["item_purchases_not_classified"] = _money(g["items"])
        if can_check:
            q = qb.get(payee, Decimal(0))
            row["quickbooks_report"] = _money(q)
            row["matches_quickbooks"] = abs(q - g["expense"]) < Decimal("0.01")
        rows.append((g["expense"], row))
    if can_check:  # vendors QuickBooks counts that this app found no expense lines for
        seen = {payee for (payee, _) in groups}
        for name, q in qb.items():
            if name not in seen and q and (not needle or _name_matches(needle, name)):
                rows.append((Decimal(0), {"vendor": name, "expenses_excl_tax": "0.00",
                                          "currency": HOME, "expense_lines": 0,
                                          "other_amounts_paid": "0.00",
                                          "quickbooks_report": _money(q), "matches_quickbooks": False}))
    rows.sort(key=lambda x: x[0], reverse=True)
    totals = {}
    for e, row in rows:
        totals[row["currency"]] = totals.get(row["currency"], Decimal(0)) + e
    result = {
        "period": "all synced transactions" if all_time else f"{start} to {end}",
        "definition": "Expenses = bill, cheque, credit card charge and journal entry lines posted "
                      "to expense, cost of goods sold or other expense accounts, minus vendor "
                      "credits, before sales tax. This matches QuickBooks' 'Expenses by Vendor' "
                      "reports. other_amounts_paid = sales tax plus anything not posted to an "
                      "expense account (equipment, inventory, loan payments).",
        "totals": [{"currency": k, "expenses_excl_tax": _money(v)} for k, v in totals.items()],
        "rows": _clean_rows([r for _, r in rows[:limit]]),
    }
    if needle:
        result["filtered_to_vendors_matching"] = needle
        result["note_on_totals"] = "totals cover only the vendors listed in rows"
    if can_check:
        if needle:  # QuickBooks' figure for the matched vendors only, never the all-vendor total
            result["quickbooks_report_total"] = _money(sum(
                (q for n, q in qb.items() if _name_matches(needle, n)), Decimal(0)))
        else:
            result["quickbooks_report_total"] = _money(qb_total)
        mism = [r["vendor"] for _, r in rows if r.get("matches_quickbooks") is False]
        result["all_vendors_match_quickbooks"] = not mism
        if mism:
            result["warning"] = ("These vendors differ from QuickBooks' Expenses by Vendor report: "
                                 + ", ".join(mism[:10]) + ". Quote quickbooks_report for them.")
    else:
        result["quickbooks_check"] = ("Not checked: QuickBooks' report is stored per calendar "
                                      "year, so a check is only possible for 'all time' or whole years.")
    return result


def get_sales_by_customer(ctx: ToolContext, from_date: str | None, to_date: str | None,
                          limit: int, combine_jobs: bool) -> dict:
    c = ctx.company()
    start, end = _range(from_date, to_date, ctx, c["company_file"])
    rows = ctx.query(
        "SELECT txn_type, entity_name, subtotal, total_amount, currency FROM transactions "
        "WHERE company_file = ? AND txn_date BETWEEN ? AND ? "
        "AND txn_type IN ('Invoice', 'SalesReceipt', 'CreditMemo')",
        (c["company_file"], start.isoformat(), end.isoformat()))

    def customer(r):
        name = r["entity_name"] or "(no customer)"
        return name.split(":")[0] if combine_jobs else name

    def signed(r):
        amount = _dec(r["subtotal"]) if r["subtotal"] is not None else _dec(r["total_amount"])
        if amount is None:
            return None
        return -amount if r["txn_type"] == "CreditMemo" else amount

    groups = _sum_by_currency(rows, customer, signed)
    ranked = sorted(groups.items(), key=lambda kv: kv[1]["total"], reverse=True)
    totals = _sum_by_currency(rows, lambda r: "all", signed)
    return {
        "period": f"{start} to {end}",
        "note": "Sales = invoices + sales receipts minus credit memos, using the amount before "
                "sales tax. This is a sales-document view by customer; the Profit & Loss "
                "report is the authoritative revenue figure."
                + (" Jobs are combined under their customer." if combine_jobs else ""),
        "totals": [{"currency": k[1], "total": _money(v["total"]), "documents": v["count"]}
                   for k, v in totals.items()],
        "rows": _clean_rows([{
            "customer": k[0], "sales_before_tax": _money(v["total"]), "currency": k[1],
            "documents": v["count"],
        } for k, v in ranked[:limit]]),
    }


def get_open_items(ctx: ToolContext, kind: str, as_of: str | None, overdue_only: bool,
                   limit: int) -> dict:
    c = ctx.company()
    as_of_d = _date_arg(as_of, "as_of") or date.today()
    txn_type = "Invoice" if kind == "invoices" else "Bill"
    rows = ctx.query(
        "SELECT txn_id, ref_number, entity_name, txn_date, due_date, total_amount, "
        "balance_remaining, currency FROM transactions WHERE company_file = ? AND txn_type = ?",
        (c["company_file"], txn_type))
    items = []
    buckets: dict[tuple[str, str], Decimal] = {}
    for r in rows:
        bal = _dec(r["balance_remaining"])
        if bal is None or bal <= 0:
            continue
        due = None
        try:
            due = date.fromisoformat((r["due_date"] or r["txn_date"] or "")[:10])
        except ValueError:
            pass
        days = (as_of_d - due).days if due else None
        if overdue_only and (days is None or days <= 0):
            continue
        bucket = ("current" if days is None or days <= 0 else "1-30 days" if days <= 30 else
                  "31-60 days" if days <= 60 else "61-90 days" if days <= 90 else "over 90 days")
        cur = r["currency"] or HOME
        buckets[(bucket, cur)] = buckets.get((bucket, cur), Decimal(0)) + bal
        items.append({**r, "_bal": bal, "_days": days if days is not None else -10**6})
    items.sort(key=lambda r: (r["_days"], r["_bal"]), reverse=True)
    _, last = ctx.db.txn_date_range(c["company_file"])
    return {
        "as_of": as_of_d.isoformat(),
        "transactions_last_date": last,
        "note": ("Open " + kind + " with an unpaid balance"
                 + (", past their due date" if overdue_only else "") +
                 ". Days overdue are counted from the due date to as_of."),
        "totals_by_age": [{"age": k[0], "currency": k[1], "open_balance": _money(v)}
                          for k, v in sorted(buckets.items())],
        "count": len(items),
        "rows": _clean_rows([{
            "ref": r["ref_number"], ("customer" if kind == "invoices" else "vendor"): r["entity_name"],
            "date": r["txn_date"], "due": r["due_date"], "total": r["total_amount"],
            "open_balance": _money(r["_bal"]), "currency": r["currency"] or HOME,
            "days_overdue": r["_days"] if r["_days"] > 0 else 0,
        } for r in items[:limit]]),
    }


_DUP_TYPES = {
    "bills": ("Bill",),
    "invoices": ("Invoice",),
    "vendor_payments": ("Check", "BillPaymentCheck", "CreditCardCharge"),
    "customer_payments": ("ReceivePayment",),
}


def find_possible_duplicates(ctx: ToolContext, kind: str, from_date: str | None,
                             to_date: str | None, max_days_apart: int) -> dict:
    c = ctx.company()
    start, end = _range(from_date, to_date, ctx, c["company_file"])
    types = _DUP_TYPES[kind]
    placeholders = ", ".join("?" for _ in types)
    rows = ctx.query(
        "SELECT txn_type, txn_id, ref_number, entity_name, txn_date, total_amount, memo, currency "
        f"FROM transactions WHERE company_file = ? AND txn_type IN ({placeholders}) "
        "AND txn_date BETWEEN ? AND ? ORDER BY entity_name, txn_date",
        (c["company_file"], *types, start.isoformat(), end.isoformat()))
    flagged = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a["entity_name"] != b["entity_name"]:
                break
            reasons = []
            amt_a, amt_b = _dec(a["total_amount"]), _dec(b["total_amount"])
            try:
                gap = abs((date.fromisoformat(b["txn_date"][:10]) -
                           date.fromisoformat(a["txn_date"][:10])).days)
            except (TypeError, ValueError):
                gap = None
            if amt_a is not None and amt_a == amt_b and gap is not None and gap <= max_days_apart:
                reasons.append(f"same amount within {gap} day(s)")
            if a["ref_number"] and a["ref_number"] == b["ref_number"] and a["txn_type"] == b["txn_type"]:
                reasons.append("same reference number")
            if reasons:
                flagged.append({
                    "payee_or_customer": a["entity_name"], "reason": " and ".join(reasons),
                    "first": f"{a['txn_type']} {a['ref_number'] or ''} on {a['txn_date']} "
                             f"for {a['total_amount']}".replace("  ", " "),
                    "second": f"{b['txn_type']} {b['ref_number'] or ''} on {b['txn_date']} "
                              f"for {b['total_amount']}".replace("  ", " "),
                })
    return {
        "period": f"{start} to {end}",
        "note": "These are POSSIBLE duplicates found by simple rules (same payee/customer and "
                "the same amount close together, or the same reference number). They are not "
                "confirmed errors; each one needs a person to check it.",
        "pairs_flagged": len(flagged),
        "rows": _clean_rows(flagged[:50]),
    }


def get_balance_sheet(ctx: ToolContext, as_of: str | None) -> dict:
    c = ctx.company()
    dates = ctx.db.bs_dates(c["company_file"])
    if not dates:
        raise ToolError("No Balance Sheet report has been synced yet. Run the Web Connector.")
    wanted = _date_arg(as_of, "as_of")
    if wanted is None:
        chosen = dates[-1]
    else:
        earlier = [d for d in dates if d <= wanted.isoformat()]
        if not earlier:
            raise ToolError(f"No Balance Sheet stored on or before {wanted}. Available: {dates}")
        chosen = earlier[-1]
    rows = ctx.query("SELECT row_kind, label, amount FROM bs_lines WHERE company_file = ? "
                     "AND as_of = ? ORDER BY row_no", (c["company_file"], chosen))
    out, stack, totals = [], [], {}
    for r in rows:
        label = (r["label"] or "").strip()
        low = label.lower()
        if r["row_kind"] in ("TotalRow", "SubtotalRow") and low.startswith("total "):
            name = low[6:].strip()
            while stack and stack[-1].lower() != name:  # close the matching heading
                stack.pop()
            if stack:
                stack.pop()
            totals[low] = r["amount"]
            out.append({"level": len(stack), "line": label, "amount": r["amount"], "kind": "total"})
            continue
        if r["row_kind"] == "TextRow":
            out.append({"level": len(stack), "line": label, "amount": None, "kind": "heading"})
            stack.append(label)
            continue
        out.append({"level": len(stack), "line": label, "amount": r["amount"], "kind": "line"})
    assets = _dec(totals.get("total assets"))
    l_and_e = _dec(totals.get("total liabilities & equity") or totals.get("total liabilities and equity"))
    return {
        "source": "QuickBooks' own Balance Sheet report, home currency, as QuickBooks calculates "
                  "it (including Net Income and Retained Earnings in equity).",
        "as_of": chosen,
        "as_of_note": (None if wanted is None or chosen == wanted.isoformat() else
                       f"No report stored for {wanted}; showing the latest one before it."),
        "available_as_of_dates": dates,
        "total_assets": _money(assets),
        "total_liabilities_and_equity": _money(l_and_e),
        "balances": (None if assets is None or l_and_e is None else assets == l_and_e),
        "rows": _clean_rows(out),
    }


# ---- Milestone 4: items and QuickBooks' own reports -----------------------------------

REPORT_KEYS = {
    "sales_by_rep": "Sales by Rep Summary: sales per sales rep",
    "inventory_valuation": "Inventory Valuation Summary: quantity on hand, average cost, asset value, "
                           "sales price and retail value per inventory item, grouped as in QuickBooks",
    "sales_by_item": "Sales by Item Summary: quantity, amount, cost, gross margin per item",
    "sales_by_customer": "Sales by Customer Summary: sales per customer and job",
    "income_by_customer": "Income by Customer Summary: income per customer",
    "purchases_by_item": "Purchases by Item Summary: quantity and amount bought per item",
    "purchases_by_vendor": "Purchases by Vendor Summary: amount bought per vendor",
    "customer_balances": "Customer Balance Summary: open balance per customer",
    "vendor_balances": "Vendor Balance Summary: open balance per vendor",
    "trial_balance": "Trial Balance: debit and credit balance of every account",
    "ar_aging": "A/R Aging Summary: what each customer owes, split into current, 1-30, 31-60, 61-90 "
                "and over 90 days past due",
    "ap_aging": "A/P Aging Summary: what is owed to each vendor, split into the same aging buckets",
    "profit_and_loss_by_class": "Profit & Loss by Class: income and expenses per class (columns per class)",
    "profit_and_loss_by_job": "Profit & Loss by Job: income and expenses per customer job",
    "inventory_stock_status": "Inventory Stock Status by Item: on hand, on order, reorder point per item",
    "sales_tax_liability": "Sales Tax Liability: tax collected and owed per tax agency",
    "profit_and_loss_all_time": "Profit & Loss for all dates (QuickBooks' All Transactions P&L)",
}


def search_items(ctx: ToolContext, name_contains: str | None, item_type: str | None,
                 include_inactive: bool, limit: int) -> dict:
    c = ctx.company()
    sql = ("SELECT item_type, full_name, description, sales_price, purchase_cost, quantity_on_hand, "
           "average_cost, income_account, expense_account, asset_account, is_active FROM items "
           "WHERE company_file = ?" + _active_clause(include_inactive))
    params: list[Any] = [c["company_file"]]
    if item_type:
        sql += " AND item_type = ?"
        params.append(item_type)
    rows = ctx.query(sql + " ORDER BY full_name", tuple(params))
    if not rows and not ctx.query("SELECT 1 FROM items WHERE company_file = ? LIMIT 1", (c["company_file"],)):
        raise ToolError("Items have not been synced yet. Run a sync with the latest version.")
    if name_contains:
        names = [r["full_name"] for r in rows if r["full_name"]]
        rows = [r for r in rows if r["full_name"] and (
            _name_matches(name_contains, r["full_name"]) or _name_matches(name_contains, r["description"] or ""))]
        if not rows:
            raise _no_match_error("item", name_contains, names)
    out = []
    for r in rows[:limit]:
        qty, avg = _dec(r["quantity_on_hand"]), _dec(r["average_cost"])
        out.append({
            "item": r["full_name"], "type": r["item_type"], "description": r["description"],
            "on_hand": r["quantity_on_hand"], "average_cost": r["average_cost"],
            "asset_value_qty_x_avg_cost": _money(qty * avg) if qty is not None and avg is not None else None,
            "sales_price": r["sales_price"], "purchase_cost": r["purchase_cost"],
            "income_account": r["income_account"], "expense_or_cogs_account": r["expense_account"],
            "asset_account": r["asset_account"], "active": r["is_active"],
        })
    return {
        "as_of_utc": ctx.as_of(c["company_file"], "items"),
        "note": "Item list as stored in QuickBooks. For inventory values grouped and totalled the "
                "way QuickBooks reports them (e.g. a whole category like 'Hockey Sticks'), use "
                "get_quickbooks_report with report='inventory_valuation'.",
        "matches": len(rows),
        "rows": _clean_rows(out),
    }


def _with_levels(rows: list[dict]) -> list[dict]:
    out, stack = [], []
    for r in rows:
        label = (r.get("label") or "").strip()
        low = label.lower()
        if r["row_kind"] in ("TotalRow", "SubtotalRow") and low.startswith("total "):
            name = low[6:].strip()
            if any(h.lower() == name for h in stack):
                while stack and stack[-1].lower() != name:
                    stack.pop()
                stack.pop()
            out.append({"level": len(stack), "kind": "total", "line": label, **r["values"]})
            continue
        if r["row_kind"] == "TextRow":
            out.append({"level": len(stack), "kind": "heading", "line": label})
            stack.append(label)
            continue
        out.append({"level": len(stack), "kind": "total" if low == "total" else "line",
                    "line": label, **r["values"]})
    return out


def _filter_section(rows: list[dict], needle: str) -> list[dict]:
    """Rows whose line matches, plus everything inside a matching heading up to
    and including its total line."""
    out, i = [], 0
    while i < len(rows):
        r = rows[i]
        if _name_matches(needle, r["line"] or ""):
            out.append(r)
            if r["kind"] == "heading":
                lvl = r["level"]
                i += 1
                while i < len(rows):
                    out.append(rows[i])
                    if rows[i]["kind"] == "total" and rows[i]["level"] == lvl:
                        break
                    i += 1
        i += 1
    return out


def get_quickbooks_report(ctx: ToolContext, report: str, period: str | None,
                          section_contains: str | None) -> dict:
    c = ctx.company()
    index = [x for x in ctx.db.report_index(c["company_file"]) if x["report_key"] == report]
    if not index:
        raise ToolError(f"The {report} report has not been synced (or QuickBooks did not provide it "
                        "in the last sync; see the status page).")
    periods = [x["period"] for x in index]
    chosen = period or ("as_of" if "as_of" in periods else "all")
    if chosen not in periods:
        raise ToolError(f"No {report} report stored for period {chosen!r}. Available: {periods}")
    snap = ctx.db.get_report(c["company_file"], report, chosen)
    rows = _with_levels(snap["rows"])
    if section_contains:
        picked = _filter_section(rows, section_contains)
        if not picked:
            raise _no_match_error("line in this report", section_contains,
                                  [r["line"] for r in rows if r["line"]])
        rows = picked
    capped = len(rows) > 150
    return {
        "source": f"QuickBooks' own {REPORT_KEYS[report].split(':')[0]} report, figures exactly as "
                  "QuickBooks calculated them (home currency).",
        "report": report,
        "period": ("as of " + snap["to_date"]) if chosen == "as_of" else
                  f"{snap['from_date']} to {snap['to_date']}" + (" (all time)" if chosen == "all" else ""),
        "available_periods": periods,
        "columns": snap["columns"],
        "filtered_to": section_contains,
        "rows_truncated": capped,
        "rows": _clean_rows(rows[:150]),
    }


def _rep_names(ctx: ToolContext, company_file: str) -> dict[str, str]:
    return {r["initial"]: (r["name"] or r["initial"]) for r in ctx.query(
        "SELECT initial, name FROM sales_reps WHERE company_file = ?", (company_file,)) if r["initial"]}


def get_sales_by_rep(ctx: ToolContext, from_date: str | None, to_date: str | None,
                     rep_contains: str | None, limit: int) -> dict:
    c = ctx.company()
    cf = c["company_file"]
    start, end = _range(from_date, to_date, ctx, cf)
    reps = _rep_names(ctx, cf)
    rows = ctx.query(
        "SELECT txn_type, sales_rep, subtotal, total_amount, currency FROM transactions "
        "WHERE company_file = ? AND txn_date BETWEEN ? AND ? "
        "AND txn_type IN ('Invoice', 'SalesReceipt', 'CreditMemo')",
        (cf, start.isoformat(), end.isoformat()))

    def rep(r):
        ini = r["sales_rep"]
        return f"{reps.get(ini, ini)} ({ini})" if ini else "(no sales rep)"

    def signed(r):
        amount = _dec(r["subtotal"]) if r["subtotal"] is not None else _dec(r["total_amount"])
        if amount is None:
            return None
        return -amount if r["txn_type"] == "CreditMemo" else amount

    groups = _sum_by_currency(rows, rep, signed)
    if rep_contains:
        names = sorted({k[0] for k in groups})
        groups = {k: v for k, v in groups.items() if _name_matches(rep_contains, k[0])}
        if not groups:
            raise _no_match_error("sales rep", rep_contains, names or sorted(reps.values()))
    ranked = sorted(groups.items(), key=lambda kv: kv[1]["total"], reverse=True)

    all_time = from_date is None and to_date is None
    qb = ctx.db.get_report(cf, "sales_by_rep", "all") if all_time else None
    qb_amounts: dict[str, Decimal] = {}
    if qb:
        col = next((c2 for c2 in qb["columns"] if c2.lower() == "amount"), qb["columns"][-1] if qb["columns"] else None)
        for r in qb["rows"]:
            if r["row_kind"] == "DataRow" and r.get("label") and col and r["values"].get(col):
                qb_amounts[r["label"]] = _dec(r["values"][col]) or Decimal(0)

    out = []
    for (name, cur), v in ranked[:limit]:
        row = {"sales_rep": name, "sales_before_tax": _money(v["total"]), "currency": cur,
               "documents": v["count"]}
        if qb:
            ini = name[name.rfind("(") + 1:-1] if name.endswith(")") else None
            full = reps.get(ini) if ini else None
            q = qb_amounts.get(full) if full in qb_amounts else qb_amounts.get(ini)
            if q is not None:
                row["quickbooks_report"] = _money(q)
                row["matches_quickbooks"] = abs(q - v["total"]) < Decimal("0.01")
        out.append(row)
    return {
        "period": "all synced transactions" if all_time else f"{start} to {end}",
        "definition": "Invoices + sales receipts - credit memos by the sales rep on each document, "
                      "before sales tax (same basis as QuickBooks' Sales by Rep reports).",
        "quickbooks_check": ("compared with QuickBooks' Sales by Rep Summary (all time)" if qb else
                             "not checked: only possible for all time"),
        "rows": _clean_rows(out),
    }


def find_names(ctx: ToolContext, name: str) -> dict:
    """Look a name up everywhere at once, so the right lookup can be chosen."""
    c = ctx.company()
    cf = c["company_file"]
    pools = [
        ("customer", "SELECT full_name AS n FROM customers WHERE company_file = ?"),
        ("vendor", "SELECT name AS n FROM vendors WHERE company_file = ?"),
        ("item", "SELECT full_name AS n FROM items WHERE company_file = ?"),
        ("account", "SELECT full_name AS n FROM accounts WHERE company_file = ?"),
        ("sales rep", "SELECT COALESCE(name, initial) || ' (initials ' || COALESCE(initial, '?') || ')' AS n "
                      "FROM sales_reps WHERE company_file = ?"),
        ("payee or name on transactions",
         "SELECT DISTINCT entity_name AS n FROM transactions WHERE company_file = ? AND entity_name IS NOT NULL"),
        ("employee, class or other name", "SELECT full_name || ' (' || kind || ')' AS n FROM other_lists "
                                          "WHERE company_file = ?"),
        ("name in the General Ledger",
         "SELECT DISTINCT name AS n FROM ledger_lines WHERE company_file = ? AND name IS NOT NULL"),
    ]
    found, everything = [], []
    for kind, sql in pools:
        for r in ctx.query(sql, (cf,)):
            if not r["n"]:
                continue
            everything.append(r["n"])
            if _name_matches(name, r["n"]):
                found.append({"kind": kind, "name": r["n"]})
    seen, unique = set(), []
    for f in found:
        key = (f["kind"], f["name"])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    if not unique:
        raise _no_match_error("customer, vendor, item, account, sales rep or payee", name, sorted(set(everything)))
    return {"query": name, "matches": len(unique), "rows": _clean_rows(unique[:30]),
            "next_step": "Use the lookup that fits the kind: customer -> get_sales_by_customer / "
                         "search_transactions; vendor -> get_expenses_by_vendor; item -> search_items / "
                         "get_quickbooks_report; sales rep -> get_sales_by_rep; account -> "
                         "get_profit_and_loss / get_balance_sheet / query_ledger; employee or any "
                         "name in the General Ledger -> query_ledger (payroll, deposits, transfers)."}


def get_tax_summary(ctx: ToolContext, from_date: str | None, to_date: str | None) -> dict:
    c = ctx.company()
    cf = c["company_file"]
    start, end = _range(from_date, to_date, ctx, cf)
    tax_items = {r["full_name"] or r["name"]: r for r in ctx.query(
        "SELECT name, full_name, tax_rate, tax_agency, description FROM items "
        "WHERE company_file = ? AND item_type IN ('SalesTax', 'SalesTaxGroup')", (cf,))}
    codes = ctx.query("SELECT name, description, is_taxable, is_active, sales_tax_item, purchase_tax_item "
                      "FROM tax_codes WHERE company_file = ? ORDER BY name", (cf,))
    lines = ctx.query(
        "SELECT t.txn_type, t.currency, l.tax_code, l.amount, l.line_kind FROM transaction_lines l "
        "JOIN transactions t ON t.company_file = l.company_file AND t.txn_type = l.txn_type "
        "AND t.txn_id = l.txn_id WHERE t.company_file = ? AND t.txn_date BETWEEN ? AND ? "
        "AND l.line_kind IN ('sales', 'expense', 'item')",
        (cf, start.isoformat(), end.isoformat()))
    base: dict[tuple[str, str, str], Decimal] = {}
    for ln in lines:
        amount = _dec(ln["amount"])
        if amount is None:
            continue
        if ln["txn_type"] in ("Invoice", "SalesReceipt", "CreditMemo"):
            side, sign = "sales", (-1 if ln["txn_type"] == "CreditMemo" else 1)
        elif ln["txn_type"] in ("Bill", "Check", "CreditCardCharge", "VendorCredit"):
            side, sign = "purchases", (-1 if ln["txn_type"] == "VendorCredit" else 1)
        else:
            continue
        key = (side, ln["tax_code"] or "(no tax code)", ln["currency"] or HOME)
        base[key] = base.get(key, Decimal(0)) + sign * amount
    header = ctx.query(
        "SELECT txn_type, tax_total, currency FROM transactions WHERE company_file = ? AND "
        "txn_date BETWEEN ? AND ? AND txn_type IN ('Invoice', 'SalesReceipt', 'CreditMemo') "
        "AND tax_total IS NOT NULL", (cf, start.isoformat(), end.isoformat()))
    collected: dict[str, Decimal] = {}
    for r in header:
        v = _dec(r["tax_total"])
        if v is not None:
            cur = r["currency"] or HOME
            collected[cur] = collected.get(cur, Decimal(0)) + (-v if r["txn_type"] == "CreditMemo" else v)
    payable = ctx.query(
        "SELECT full_name, balance, currency FROM accounts WHERE company_file = ? AND "
        "account_type = 'OtherCurrentLiability' AND (lower(full_name) LIKE '%gst%' OR lower(full_name) "
        "LIKE '%hst%' OR lower(full_name) LIKE '%pst%' OR lower(full_name) LIKE '%qst%' OR "
        "lower(full_name) LIKE '%tax%')", (cf,))

    def item_info(name):
        it = tax_items.get(name) if name else None
        return (f"{name} ({it['tax_rate']}%, agency: {it['tax_agency'] or '-'})" if it and it["tax_rate"]
                else name)

    if not codes and not tax_items:
        note_codes = "Tax codes have not been synced yet (run a sync with the latest version)."
    else:
        note_codes = None
    return {
        "period": f"{start} to {end}",
        "note": "Taxable amounts are line amounts before tax, by the tax code on each line. "
                "'Tax payable' balances are the current balances of the tax liability accounts. "
                "This is a summary for review, not a tax return; file from QuickBooks' own tax reports.",
        "tax_codes_note": note_codes,
        "tax_codes": _clean_rows([{
            "code": r["name"], "description": r["description"], "taxable": r["is_taxable"],
            "sales_tax_item": item_info(r["sales_tax_item"]),
            "purchase_tax_item": item_info(r["purchase_tax_item"]), "active": r["is_active"],
        } for r in codes]),
        "tax_items": _clean_rows([{"tax_item": k, "rate_percent": v["tax_rate"], "agency": v["tax_agency"],
                                   "description": v["description"]} for k, v in tax_items.items()]),
        "sales_tax_on_sales_documents": [{"currency": k, "tax_total": _money(v)} for k, v in collected.items()],
        "tax_payable_balances": _clean_rows([{"account": r["full_name"], "balance": r["balance"],
                                              "currency": r["currency"] or HOME} for r in payable]),
        "rows": [{"side": k[0], "tax_code": k[1], "currency": k[2], "amount_before_tax": _money(v)}
                 for k, v in sorted(base.items())],
    }


def get_jobs(ctx: ToolContext, customer_contains: str | None, status: str | None,
             include_inactive: bool, limit: int) -> dict:
    c = ctx.company()
    cf = c["company_file"]
    jobs = ctx.query(
        "SELECT full_name, parent_name, job_status, job_type, job_start_date, job_projected_end_date, "
        "job_end_date, job_description, total_balance, currency, is_active FROM customers "
        "WHERE company_file = ? AND COALESCE(sublevel, 0) > 0" + _active_clause(include_inactive)
        + " ORDER BY full_name", (cf,))
    if customer_contains:
        names = [j["full_name"] for j in jobs]
        jobs = [j for j in jobs if _name_matches(customer_contains, j["full_name"])]
        if not jobs:
            raise _no_match_error("job", customer_contains, names)
    if status:
        jobs = [j for j in jobs if (j["job_status"] or "").lower() == status.lower()]
    sales = {}
    for r in ctx.query("SELECT entity_name, txn_type, subtotal, total_amount FROM transactions WHERE "
                       "company_file = ? AND txn_type IN ('Invoice', 'SalesReceipt', 'CreditMemo')", (cf,)):
        v = _dec(r["subtotal"]) if r["subtotal"] is not None else _dec(r["total_amount"])
        if v is not None and r["entity_name"]:
            sales[r["entity_name"]] = sales.get(r["entity_name"], Decimal(0)) + (
                -v if r["txn_type"] == "CreditMemo" else v)
    return {
        "note": "Jobs are QuickBooks sub-customers. sales_before_tax adds the job's invoices and sales "
                "receipts minus credit memos (all synced dates). For job profit use "
                "get_quickbooks_report or the transactions of that job.",
        "jobs_matching": len(jobs),
        "rows": _clean_rows([{
            "job": j["full_name"], "customer": j["parent_name"], "status": j["job_status"],
            "type": j["job_type"], "start": j["job_start_date"],
            "projected_end": j["job_projected_end_date"], "end": j["job_end_date"],
            "description": j["job_description"], "open_balance": j["total_balance"],
            "sales_before_tax": _money(sales.get(j["full_name"], Decimal(0))),
            "currency": j["currency"] or HOME,
        } for j in jobs[:limit]]),
    }


def get_export_link(ctx: ToolContext, dataset: str, from_date: str | None, to_date: str | None,
                    report: str | None, period: str | None, txn_type: str | None = None) -> dict:
    """A download link for a CSV export (the user clicks it in the chat)."""
    from ..exports import DATASETS, dataset_rows
    c = ctx.company()
    if dataset == "quickbooks_report":
        if not report:
            raise ToolError("Say which report, e.g. report='inventory_valuation'.")
        index = [x for x in ctx.db.report_index(c["company_file"]) if x["report_key"] == report]
        periods = [x["period"] for x in index]
        chosen = period or ("as_of" if "as_of" in periods else "all")
        if chosen not in periods:
            raise ToolError(f"No {report} report stored for {chosen!r}. Available: {periods}")
        return {"download_url": f"/export/report/{report}/{chosen}.csv",
                "description": f"QuickBooks {report.replace('_', ' ')} report ({chosen})",
                "note": "Tell the user to click the download button under this answer."}
    for d, nm in ((from_date, "from_date"), (to_date, "to_date")):
        _date_arg(d, nm)
    from ..exports import ExportError
    try:
        header, rows = dataset_rows(ctx.db, c["company_file"], dataset, from_date, to_date, txn_type)
    except ExportError as exc:
        raise ToolError(str(exc)) from exc
    query = "&".join(f"{k}={v}" for k, v in (("from", from_date), ("to", to_date), ("type", txn_type)) if v)
    return {"download_url": f"/export/{dataset}.csv" + (f"?{query}" if query else ""),
            "description": DATASETS[dataset][3] + (f", {txn_type} only" if txn_type else "")
                           + (f", {from_date or 'start'} to {to_date or 'end'}" if (from_date or to_date) else ""),
            "rows_in_file": len(rows), "columns": header,
            "note": "Tell the user to click the download button under this answer."}


CHART_TYPES = ["bar", "horizontal_bar", "line"]


def make_chart(ctx: ToolContext, chart_type: str, title: str, labels: list, values: list,
               series_name: str | None, values_2: list | None, series_2_name: str | None,
               value_format: str) -> dict:
    """Describe a chart for the chat page to draw. The chat service checks first that
    every value came from a lookup made for this question."""
    if not labels or len(labels) != len(values):
        raise ToolError("labels and values must be the same length and not empty")
    if values_2 is not None and len(values_2) != len(labels):
        raise ToolError("values_2 must have one value per label")
    series = [{"name": series_name or "Value", "values": values}]
    if values_2:
        series.append({"name": series_2_name or "Value 2", "values": values_2})
    return {
        "chart": {"type": chart_type, "title": title, "labels": labels, "series": series,
                  "format": value_format},
        "note": "The chart is drawn under your answer. Describe what it shows in a sentence or two; "
                "do not repeat every number.",
    }


from ..qbwc.sync_tasks import ALL_TXN_TYPES, NON_POSTING_TYPES  # noqa: E402

_TXN_TYPE_NAMES = list(ALL_TXN_TYPES)


_LEDGER_GROUPS = ["none", "account", "name", "month", "year", "txn_type", "account_and_month", "name_and_account"]


def query_ledger(ctx: ToolContext, account_contains: str | None, name_contains: str | None,
                 memo_contains: str | None, txn_type_contains: str | None, from_date: str | None,
                 to_date: str | None, group_by: str, sort: str, limit: int, offset: int = 0) -> dict:
    """Totals over EVERY matching posting line of QuickBooks' General Ledger."""
    c = ctx.company()
    cf = c["company_file"]
    summary = ctx.db.ledger_summary(cf)
    if not summary["months"]:
        raise ToolError("The General Ledger has not been read yet. Ask the user to run a sync "
                        "(Web Connector > Update Selected); until then use the other lookups.")
    start = _date_arg(from_date, "from_date")
    end = _date_arg(to_date, "to_date")
    if start and end and start > end:
        raise ToolError("from_date must be on or before to_date")
    sql = ("SELECT txn_type, txn_date, ref_number, name, memo, account, split_account, class_name, "
           "debit, credit, amount FROM ledger_lines WHERE company_file = ?")
    params: list[Any] = [cf]
    if start:
        sql += " AND txn_date >= ?"
        params.append(start.isoformat())
    if end:
        sql += " AND txn_date <= ?"
        params.append(end.isoformat())
    filters = (("account", account_contains), ("name", name_contains), ("memo", memo_contains),
               ("txn_type", txn_type_contains))
    for col, text in filters:
        if text:
            sql += f" AND LOWER(COALESCE({col}, '')) LIKE ?"
            params.append(f"%{text.strip().lower()}%")
    rows = ctx.query(sql, tuple(params))
    if not rows:
        hints = {}
        for col, text in filters:
            if text and col in ("account", "name"):
                pool = [r["v"] for r in ctx.query(
                    f"SELECT DISTINCT {col} AS v FROM ledger_lines WHERE company_file = ? AND {col} IS NOT NULL",
                    (cf,))]
                close = [v for v in pool if _name_matches(text, v)]
                hints[col] = close[:20] or sorted(pool)[:60]
        raise ToolError("No General Ledger lines match these filters. "
                        + (f"Names in the ledger that may be meant: {json.dumps(hints)[:1500]}" if hints else
                           "Try a wider date range or fewer filters."))

    def net(r: dict) -> Decimal:
        d, cr = _dec(r["debit"]), _dec(r["credit"])
        if d is not None or cr is not None:
            return (d or Decimal(0)) - (cr or Decimal(0))
        return _dec(r["amount"]) or Decimal(0)

    tot_d = tot_c = Decimal(0)
    groups: dict[str, dict] = {}
    for r in rows:
        r["_net"] = n = net(r)
        tot_d += n if n > 0 else 0
        tot_c += -n if n < 0 else 0
        if group_by != "none":
            key = {"account": r["account"], "name": r["name"], "month": (r["txn_date"] or "")[:7],
                   "year": (r["txn_date"] or "")[:4], "txn_type": r["txn_type"],
                   "account_and_month": f"{r['account']} | {(r['txn_date'] or '')[:7]}",
                   "name_and_account": f"{r['name']} | {r['account']}"}[group_by] or "(blank)"
            g = groups.setdefault(key, {"group": key, "lines": 0, "debits": Decimal(0), "credits": Decimal(0)})
            g["lines"] += 1
            g["debits" if n > 0 else "credits"] += abs(n)
    group_rows = []
    if groups:
        ordered = sorted(groups.values(), key=(lambda g: g["group"]) if group_by in ("month", "year", "account_and_month")
                         else (lambda g: -abs(g["debits"] - g["credits"])))
        group_rows = [{"group": g["group"], "lines": g["lines"], "debits": _money(g["debits"]),
                       "credits": _money(g["credits"]), "net_debit_minus_credit": _money(g["debits"] - g["credits"])}
                      for g in ordered[:300]]
    if sort == "largest":
        rows.sort(key=lambda r: abs(r["_net"]), reverse=True)
    else:
        rows.sort(key=lambda r: (r["txn_date"] or "", r["ref_number"] or ""), reverse=True)
    page = rows[offset:offset + limit]
    return {
        "source": "QuickBooks General Ledger: every posting line of every transaction type (including "
                  "paycheques, deposits, transfers and journal entries), read month by month. Amounts are "
                  "in home currency.",
        "ledger_coverage": summary,
        "filters": {k: v for k, v in (("account_contains", account_contains), ("name_contains", name_contains),
                                       ("memo_contains", memo_contains), ("txn_type_contains", txn_type_contains),
                                       ("from_date", from_date), ("to_date", to_date)) if v},
        "matching_lines": len(rows),
        "totals_all_matches": {"debits": _money(tot_d), "credits": _money(tot_c),
                               "net_debit_minus_credit": _money(tot_d - tot_c)},
        "how_to_read": "Totals and groups cover EVERY matching line. Expense and asset accounts grow with "
                       "debits (positive net); income, liability and equity accounts grow with credits "
                       "(negative net), so income of 1,000 shows as net -1,000. A transaction's other side "
                       "is in split_account.",
        "group_by": group_by,
        "groups_total": len(groups),
        "groups": group_rows,
        "showing": f"lines {offset + 1 if page else 0}-{offset + len(page)} of {len(rows)}",
        "next_offset": offset + len(page) if offset + len(page) < len(rows) else None,
        "rows": _clean_rows([{
            "date": r["txn_date"], "type": r["txn_type"], "num": r["ref_number"], "name": r["name"],
            "account": r["account"], "split": r["split_account"], "class": r["class_name"], "memo": r["memo"],
            "debit": r["debit"], "credit": r["credit"], "net": _money(r["_net"]),
        } for r in page]),
    }


def search_transactions(ctx: ToolContext, txn_type: str | None, name_contains: str | None,
                        from_date: str | None, to_date: str | None, min_amount: float | None,
                        ref_number: str | None, sort: str, limit: int,
                        sales_rep_contains: str | None = None, offset: int = 0) -> dict:
    c = ctx.company()
    start, end = _range(from_date, to_date, ctx, c["company_file"])
    sql = ("SELECT txn_type, ref_number, txn_date, entity_name, account_name, total_amount, "
           "subtotal, balance_remaining, memo, currency, sales_rep FROM transactions WHERE company_file = ? "
           "AND txn_date BETWEEN ? AND ?")
    params: list[Any] = [c["company_file"], start.isoformat(), end.isoformat()]
    if txn_type:
        sql += " AND txn_type = ?"
        params.append(txn_type)
    if ref_number:
        sql += " AND ref_number = ?"
        params.append(ref_number)
    rows = ctx.query(sql, tuple(params))
    if name_contains:
        names = sorted({r["entity_name"] for r in rows if r["entity_name"]})
        rows = [r for r in rows if r["entity_name"] and _name_matches(name_contains, r["entity_name"])]
        if not rows:
            raise _no_match_error("customer/vendor", name_contains, names)
    if sales_rep_contains:
        reps = _rep_names(ctx, c["company_file"])
        label = lambda ini: f"{reps.get(ini, ini)} ({ini})" if ini else ""
        rows = [r for r in rows if r["sales_rep"] and _name_matches(sales_rep_contains, label(r["sales_rep"]))]
        if not rows:
            raise _no_match_error("sales rep", sales_rep_contains, sorted(set(reps.values())))
    if min_amount is not None:
        floor = Decimal(str(min_amount))
        rows = [r for r in rows if (_dec(r["total_amount"]) or Decimal(0)) >= floor]
    if sort == "largest":
        rows.sort(key=lambda r: _dec(r["total_amount"]) or Decimal(0), reverse=True)
    else:
        rows.sort(key=lambda r: r["txn_date"] or "", reverse=True)
    totals: dict[tuple, dict] = {}
    for r in rows:  # every match, not just the rows listed below
        k = (r["txn_type"], r["currency"] or HOME)
        t = totals.setdefault(k, {"type": k[0], "currency": k[1], "count": 0, "total": Decimal(0),
                                  "open_balance": Decimal(0)})
        t["count"] += 1
        t["total"] += _dec(r["total_amount"]) or Decimal(0)
        t["open_balance"] += _dec(r["balance_remaining"]) or Decimal(0)
    page = rows[offset:offset + limit]
    return {
        "period": f"{start} to {end}",
        "matches": len(rows),
        "totals_by_type": [{**t, "total": _money(t["total"]), "open_balance": _money(t["open_balance"]),
                            "posted_to_books": t["type"] not in NON_POSTING_TYPES}
                           for t in sorted(totals.values(), key=lambda t: (t["type"], t["currency"]))],
        "showing": f"rows {offset + 1 if page else 0}-{offset + len(page)} of {len(rows)}",
        "next_offset": offset + len(page) if offset + len(page) < len(rows) else None,
        "answer_with": "Use totals_by_type for totals and counts: they cover every match. The rows are "
                       "one page only; ask again with next_offset to see more.",
        "rows": _clean_rows([{
            "type": r["txn_type"], "ref": r["ref_number"], "date": r["txn_date"],
            "name": r["entity_name"], "account": r["account_name"], "total": r["total_amount"],
            "before_tax": r["subtotal"], "open_balance": r["balance_remaining"],
            "currency": r["currency"] or HOME, "sales_rep": r["sales_rep"], "memo": r["memo"],
        } for r in page]),
    }


def get_transaction_detail(ctx: ToolContext, txn_type: str, ref_number: str) -> dict:
    c = ctx.company()
    headers = ctx.query(
        "SELECT txn_type, txn_id, ref_number, txn_date, entity_name, account_name, due_date, "
        "subtotal, tax_total, total_amount, balance_remaining, is_paid, memo, currency "
        "FROM transactions WHERE company_file = ? AND txn_type = ? AND ref_number = ?",
        (c["company_file"], txn_type, ref_number))
    if not headers:
        raise ToolError(f"No {txn_type} with reference number {ref_number!r} was found.")
    out = []
    for h in headers[:3]:
        lines = ctx.query(
            "SELECT line_kind, account_name, item_name, entity_name, description, quantity, rate, "
            "amount, tax_code FROM transaction_lines WHERE company_file = ? AND txn_type = ? "
            "AND txn_id = ? ORDER BY line_no", (c["company_file"], h["txn_type"], h["txn_id"]))
        h = {k: v for k, v in h.items() if k != "txn_id"}
        out.append({**h, "lines": _clean_rows(lines)})
    return {"matches": len(headers), "transactions": _clean_rows([
        {k: v for k, v in t.items() if k != "lines"} for t in out]),
        "rows": [dict(line, transaction=t["ref_number"]) for t in out for line in t["lines"]]}


# ---- registry ------------------------------------------------------------------

_INACTIVE = Param("include_inactive", "boolean", "Include inactive records. Default false.", default=False)

TOOLS: list[Tool] = [
    Tool("get_company_overview",
         "Company name and location, QuickBooks edition, when data was last synced, how many "
         "records each list has, and which kinds of data are and are not available yet.",
         get_company_overview),
    Tool("get_customer_balances",
         "Customers who owe money (accounts receivable), largest first, plus receivable totals "
         "per currency. Use for 'who owes us', 'outstanding balances', 'total receivables'.",
         get_customer_balances,
         [Param("min_balance", "number", "Only customers owing at least this amount. Default 0.01.",
                default=0.01, minimum=0, maximum=1e12),
          Param("limit", "integer", "Maximum customers to list, 1-50. Default 10.", default=10,
                minimum=1, maximum=50),
          _INACTIVE]),
    Tool("get_vendor_balances",
         "Vendors the company owes money to (accounts payable), largest first, plus payable "
         "totals per currency.",
         get_vendor_balances,
         [Param("min_balance", "number", "Only vendors owed at least this amount. Default 0.01.",
                default=0.01, minimum=0, maximum=1e12),
          Param("limit", "integer", "Maximum vendors to list, 1-50. Default 10.", default=10,
                minimum=1, maximum=50),
          _INACTIVE]),
    Tool("get_account_balances",
         "Balances of individual balance-sheet accounts as stored on each account in "
         "QuickBooks. For a balance sheet or totals use get_balance_sheet instead; this tool "
         "has no Net Income/Retained Earnings lines.",
         get_account_balances,
         [Param("account_type", "string", "Optional: only this balance-sheet account type.",
                enum=BALANCE_SHEET_TYPES),
          _INACTIVE]),
    Tool("search_contacts",
         "Find customers or vendors by part of their name, city or province, with contact "
         "details and current balance.",
         search_contacts,
         [Param("kind", "string", "customer or vendor.", required=True, enum=["customer", "vendor"]),
          Param("name_contains", "string", "Optional text the name or company name contains.",
                max_length=60),
          Param("city", "string", "Optional exact city.", max_length=60),
          Param("province", "string", "Optional province/state code or name as stored, e.g. ON.",
                max_length=40),
          _INACTIVE,
          Param("limit", "integer", "Maximum results, 1-50. Default 20.", default=20,
                minimum=1, maximum=50)]),
    Tool("list_accounts",
         "The chart of accounts: names, numbers and types (no balances). Optionally one type.",
         list_accounts,
         [Param("account_type", "string", "Optional account type filter.", enum=ACCOUNT_TYPES),
          _INACTIVE]),
    Tool("get_data_coverage",
         "Which transaction types are synced, how many, and their first and last dates, plus "
         "the months that have a Profit & Loss report. Call this first for any question about "
         "a period ('last month', 'this year', 'Q3') to know which dates the data covers.",
         get_data_coverage),
    Tool("make_chart",
         "Draw a chart under the answer when the user asks for a chart, graph or visual. FIRST get "
         "the numbers with another lookup in this same question, then pass exactly those numbers "
         "here (values not returned by a lookup are rejected). bar = compare categories, "
         "horizontal_bar = rankings or long names, line = trends over time. Max 40 points.",
         make_chart,
         [Param("chart_type", "string", "bar, horizontal_bar or line.", required=True, enum=CHART_TYPES),
          Param("title", "string", "Short title including the period and currency.", required=True, max_length=80),
          Param("labels", "array", "Category or period labels, in order.", required=True,
                items_type="string", max_items=40),
          Param("values", "array", "One number per label, copied from a lookup result.", required=True,
                items_type="number", max_items=40),
          Param("series_name", "string", "Name of the values series, e.g. 'Income'.", max_length=40),
          Param("values_2", "array", "Optional second series (e.g. expenses), one number per label.",
                items_type="number", max_items=40),
          Param("series_2_name", "string", "Name of the second series.", max_length=40),
          Param("value_format", "string", "money, number or percent. Default money.", default="money",
                enum=["money", "number", "percent"])]),
    Tool("get_export_link",
         "Give the user a CSV/Excel download of synced data: transactions, transaction_lines, "
         "customers, jobs, vendors, items, accounts, sales_reps, tax_codes, or a stored QuickBooks "
         "report. Use when the user asks to export, extract or download data.",
         get_export_link,
         [Param("dataset", "string", "What to export.", required=True,
                enum=["transactions", "transaction_lines", "customers", "jobs", "vendors", "items",
                      "accounts", "sales_reps", "tax_codes", "quickbooks_report"]),
          Param("from_date", "string", "Optional start date YYYY-MM-DD (transactions/lines only).", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD (transactions/lines only).", max_length=10),
          Param("txn_type", "string", "Optional: only one transaction type (transactions/lines).",
                enum=_TXN_TYPE_NAMES),
          Param("report", "string", "For dataset=quickbooks_report: which report.", enum=list(REPORT_KEYS)),
          Param("period", "string", "For reports: 'all', 'as_of' or a year.", max_length=6)]),
    Tool("get_tax_summary",
         "Sales tax overview: tax codes (GST/HST/PST/QST etc.) with their tax items, rates and "
         "agencies; amounts before tax per tax code on sales and on purchases; tax on sales "
         "documents; and current balances of the tax payable accounts.",
         get_tax_summary,
         [Param("from_date", "string", "Optional start date YYYY-MM-DD.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD.", max_length=10)]),
    Tool("get_jobs",
         "Jobs (sub-customers): status, type, dates, description, open balance and sales.",
         get_jobs,
         [Param("customer_contains", "string", "Optional part of the job or customer name.", max_length=60),
          Param("status", "string", "Optional job status.", enum=["Awarded", "Closed", "InProgress",
                "None", "NotAwarded", "Pending"]),
          _INACTIVE,
          Param("limit", "integer", "How many jobs, 1-50. Default 20.", default=20, minimum=1, maximum=50)]),
    Tool("find_names",
         "Look up a name across customers, vendors, items, accounts, sales reps and payees at once "
         "and say what kind of thing it is. Use this first whenever you are not sure what a name refers to.",
         find_names,
         [Param("name", "string", "The name or part of it.", required=True, max_length=60)]),
    Tool("get_sales_by_rep",
         "Sales per sales rep (invoices + sales receipts - credit memos, before tax), checked against "
         "QuickBooks' Sales by Rep Summary for all-time questions. Leave dates empty for all time.",
         get_sales_by_rep,
         [Param("from_date", "string", "Optional start date YYYY-MM-DD.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD.", max_length=10),
          Param("rep_contains", "string", "Optional sales rep name or initials.", max_length=60),
          Param("limit", "integer", "How many reps, 1-50. Default 20.", default=20, minimum=1, maximum=50)]),
    Tool("search_items",
         "Find products and services (items): type, quantity on hand, average cost, prices and "
         "the accounts they use. Matches parent names too, e.g. 'Hockey Sticks'.",
         search_items,
         [Param("name_contains", "string", "Optional part of the item name or description.", max_length=60),
          Param("item_type", "string", "Optional item type.", enum=["Inventory", "InventoryAssembly",
                "Service", "NonInventory", "OtherCharge", "Group", "Discount", "Payment",
                "SalesTax", "SalesTaxGroup", "Subtotal", "FixedAsset"]),
          _INACTIVE,
          Param("limit", "integer", "How many to list, 1-50. Default 20.", default=20, minimum=1, maximum=50)]),
    Tool("get_quickbooks_report",
         "Read one of QuickBooks' own reports exactly as QuickBooks calculated it, with all its "
         "columns. Reports: " + "; ".join(f"{k} = {v}" for k, v in REPORT_KEYS.items()) +
         ". Use section_contains to return just one section or line with its total, e.g. "
         "report='inventory_valuation', section_contains='Hockey Sticks'.",
         get_quickbooks_report,
         [Param("report", "string", "Which report.", required=True, enum=list(REPORT_KEYS)),
          Param("period", "string", "Optional: 'all' (all time, default), 'as_of' (balance-type "
                "reports, default for them) or a year like '2040'.", max_length=6),
          Param("section_contains", "string", "Optional: only the section/line whose name contains "
                "this text, with its sub-lines and total.", max_length=60)]),
    Tool("get_balance_sheet",
         "QuickBooks' own Balance Sheet (assets, liabilities, equity with net income and "
         "retained earnings, all totals) in home currency. Use for any balance sheet, net "
         "worth, total assets/liabilities or equity question.",
         get_balance_sheet,
         [Param("as_of", "string", "Optional date YYYY-MM-DD. Default: the latest stored "
                "(covers all transactions). Year-ends with activity are also stored.", max_length=10)]),
    Tool("get_profit_and_loss",
         "Income, cost of goods sold, gross profit, expenses, other income/expense and net "
         "income per month from QuickBooks' Profit & Loss report, totals for the range, and "
         "the largest accounts. Use for revenue, expenses and profit questions.",
         get_profit_and_loss,
         [Param("from_month", "string", "First month, format YYYY-MM.", required=True, max_length=7),
          Param("to_month", "string", "Last month, format YYYY-MM.", required=True, max_length=7)]),
    Tool("get_profit_and_loss_all_time",
         "QuickBooks' own all-dates ('All Transactions') Profit & Loss: total income, COGS, gross "
         "profit, expenses, net income and largest accounts over the company's whole history. Use "
         "for 'all time', 'ever', 'since the start', 'total profit of the company' and any question "
         "without a period. Includes activity outside the synced transaction dates (e.g. payroll).",
         get_profit_and_loss_all_time),
    Tool("compare_periods",
         "Compare two periods of the Profit & Loss: totals by section and the accounts that "
         "changed most, with amounts and percentage change. Use for 'why did expenses go up', "
         "'this month vs last month', 'this quarter vs last quarter'.",
         compare_periods,
         [Param("current_from", "string", "Current period first month, YYYY-MM.", required=True, max_length=7),
          Param("current_to", "string", "Current period last month, YYYY-MM.", required=True, max_length=7),
          Param("previous_from", "string", "Comparison period first month, YYYY-MM.", required=True, max_length=7),
          Param("previous_to", "string", "Comparison period last month, YYYY-MM.", required=True, max_length=7)]),
    Tool("get_expenses_by_vendor",
         "Expenses per vendor as QuickBooks' 'Expenses by Vendor' report defines them: amounts "
         "posted to expense accounts, before sales tax, with a check against QuickBooks' own "
         "report. Use for any question about expenses, costs or debits for one vendor or all "
         "vendors. Leave both dates empty for 'all time'.",
         get_expenses_by_vendor,
         [Param("from_date", "string", "Optional start date YYYY-MM-DD. Omit for all time.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD. Omit for all time.", max_length=10),
          Param("vendor_contains", "string", "Optional part of one vendor's name.", max_length=60),
          Param("limit", "integer", "How many vendors to list, 1-50. Default 20.", default=20,
                minimum=1, maximum=50)]),
    Tool("get_spending_by_vendor",
         "Total amount paid or charged to each payee INCLUDING sales tax and non-expense "
         "purchases (equipment, inventory, loan payments): a cash-out view. Use only when the "
         "user asks how much was paid/charged in total; for expenses use get_expenses_by_vendor.",
         get_spending_by_vendor,
         [Param("from_date", "string", "Optional start date YYYY-MM-DD. Default: first transaction.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD. Default: last transaction.", max_length=10),
          Param("limit", "integer", "How many payees to list, 1-50. Default 10.", default=10, minimum=1, maximum=50)]),
    Tool("get_sales_by_customer",
         "Sales by customer (invoices + sales receipts - credit memos, before tax) in a date "
         "range, largest first.",
         get_sales_by_customer,
         [Param("from_date", "string", "Optional start date YYYY-MM-DD.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD.", max_length=10),
          Param("limit", "integer", "How many customers to list, 1-50. Default 10.", default=10, minimum=1, maximum=50),
          Param("combine_jobs", "boolean", "Add jobs into their parent customer. Default true.", default=True)]),
    Tool("get_open_items",
         "Unpaid invoices (money owed to us) or unpaid bills (money we owe) with days overdue "
         "and an aging summary.",
         get_open_items,
         [Param("kind", "string", "invoices or bills.", required=True, enum=["invoices", "bills"]),
          Param("as_of", "string", "Optional date YYYY-MM-DD to measure overdue days from. Default: today. "
                "For sample data, consider using the last transaction date.", max_length=10),
          Param("overdue_only", "boolean", "Only items past their due date. Default true.", default=True),
          Param("limit", "integer", "How many to list, 1-50. Default 20.", default=20, minimum=1, maximum=50)]),
    Tool("find_possible_duplicates",
         "Flag possible duplicate bills, invoices or payments: same payee/customer with the "
         "same amount close together, or the same reference number. Results are possible "
         "issues for a person to review, not confirmed errors.",
         find_possible_duplicates,
         [Param("kind", "string", "What to check.", required=True,
                enum=["bills", "invoices", "vendor_payments", "customer_payments"]),
          Param("from_date", "string", "Optional start date YYYY-MM-DD.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD.", max_length=10),
          Param("max_days_apart", "integer", "Days apart that still count as close, 0-60. Default 7.",
                default=7, minimum=0, maximum=60)]),
    Tool("search_transactions",
         "Find transactions by type, customer/vendor name, date range, minimum amount or "
         "reference number; newest or largest first.",
         search_transactions,
         [Param("txn_type", "string", "Optional transaction type.", enum=_TXN_TYPE_NAMES),
          Param("name_contains", "string", "Optional text in the customer/vendor/payee name.", max_length=60),
          Param("from_date", "string", "Optional start date YYYY-MM-DD.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD.", max_length=10),
          Param("min_amount", "number", "Optional minimum total amount.", minimum=0, maximum=1e12),
          Param("ref_number", "string", "Optional exact reference/document number.", max_length=40),
          Param("sales_rep_contains", "string", "Optional sales rep name or initials.", max_length=60),
          Param("sort", "string", "newest or largest. Default newest.", default="newest",
                enum=["newest", "largest"]),
          Param("limit", "integer", "How many to list, 1-50. Default 20.", default=20, minimum=1, maximum=50),
          Param("offset", "integer", "Skip this many rows (paging; use next_offset).", default=0,
                minimum=0, maximum=10_000_000)]),
    Tool("query_ledger",
         "Search and total QuickBooks' complete General Ledger: every posting line of every transaction "
         "type, including payroll/paycheques, deposits, transfers, credit card activity and journal "
         "entries. Use it for any account's activity or balance change over a period, payroll by employee, "
         "payments to or from any name, deposits, anything the other lookups don't cover, and to check "
         "totals across the whole file. Filters are case-insensitive 'contains' matches. Totals and "
         "groups always cover every matching line (not just the listed rows).",
         query_ledger,
         [Param("account_contains", "string", "Optional text in the account name, e.g. 'Payroll' or 'Chequing'.",
                max_length=80),
          Param("name_contains", "string", "Optional text in the customer/vendor/employee/other name.", max_length=80),
          Param("memo_contains", "string", "Optional text in the memo.", max_length=80),
          Param("txn_type_contains", "string", "Optional QuickBooks type as shown in reports, e.g. Paycheque, "
                "Deposit, General Journal, Bill, Invoice, Cheque, Transfer.", max_length=40),
          Param("from_date", "string", "Optional start date YYYY-MM-DD.", max_length=10),
          Param("to_date", "string", "Optional end date YYYY-MM-DD.", max_length=10),
          Param("group_by", "string", "How to total: none, account, name, month, year, txn_type, "
                "account_and_month, name_and_account. Default account.", default="account", enum=_LEDGER_GROUPS),
          Param("sort", "string", "Listed lines: newest or largest. Default newest.", default="newest",
                enum=["newest", "largest"]),
          Param("limit", "integer", "How many lines to list, 1-100. Default 20.", default=20, minimum=1, maximum=100),
          Param("offset", "integer", "Skip this many lines (paging; use next_offset).", default=0,
                minimum=0, maximum=10_000_000)]),
    Tool("get_transaction_detail",
         "Full detail of one transaction, including its lines (accounts, items, amounts, tax "
         "codes), found by type and reference number.",
         get_transaction_detail,
         [Param("txn_type", "string", "Transaction type.", required=True, enum=_TXN_TYPE_NAMES),
          Param("ref_number", "string", "Reference/document number.", required=True, max_length=40)]),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def run_tool(db: Database, name: str, args: dict | None, company: str | None = None) -> dict:
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise ToolError(f"Unknown tool {name!r}. Available: {sorted(TOOLS_BY_NAME)}")
    clean = validate_args(tool, args)
    return tool.func(ToolContext(db, company), **clean)
