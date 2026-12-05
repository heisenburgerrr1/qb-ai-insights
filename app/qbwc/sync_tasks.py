"""Units of work for one Web Connector session.

A session runs these tasks in order:

  HostQuery, CompanyQuery                       (company info)
  Accounts, Customers, Vendors                  (lists, Milestone 2)
  Invoice ... JournalEntry                      (transactions, Milestone 3)
  Deleted transactions                          (incremental runs only)
  Profit & Loss report, one per month           (QuickBooks' own P&L)

Lists and transactions are paged with qbXML iterators, upserted by
ListID / TxnID, and bookmarked with the newest TimeModified so the next
session only asks for changes. A full sync also removes local records that
no longer exist in QuickBooks.

Tasks marked optional (transactions, deletions, reports) don't stop the
session if QuickBooks rejects them: the error is recorded, the bookmark is
not moved, and the session carries on with the next task.
"""
from __future__ import annotations

import calendar
import re
import logging
from datetime import date, datetime
from typing import Callable

from ..db import Database
from . import requests as qbreq
from .parsers import (
    RsResult,
    parse_ledger_report,
    parse_name_ret,
    parse_account_ret,
    parse_company_ret,
    parse_customer_ret,
    parse_item_ret,
    parse_sales_rep_ret,
    parse_tax_code_ret,
    parse_report_generic,
    parse_host_ret,
    parse_pl_report,
    parse_txn_deleted,
    parse_txn_ret,
    parse_vendor_ret,
)

log = logging.getLogger("qbwc.sync")

PAGE_SIZE = 100
TXN_PAGE_SIZE = 50  # transactions carry line items, so smaller pages
PL_MONTHS = 240          # monthly P&L for up to 20 years with activity (all-time totals have no limit)
PL_DISCOVERY_YEARS = 10  # years checked (one yearly report each) to find activity

# (TxnDelType / label, request, Ret element)
TXN_TYPES: list[tuple[str, str, str]] = [
    ("Invoice", "InvoiceQueryRq", "InvoiceRet"),
    ("SalesReceipt", "SalesReceiptQueryRq", "SalesReceiptRet"),
    ("CreditMemo", "CreditMemoQueryRq", "CreditMemoRet"),
    ("ReceivePayment", "ReceivePaymentQueryRq", "ReceivePaymentRet"),
    ("Bill", "BillQueryRq", "BillRet"),
    ("VendorCredit", "VendorCreditQueryRq", "VendorCreditRet"),
    ("Check", "CheckQueryRq", "CheckRet"),
    ("CreditCardCharge", "CreditCardChargeQueryRq", "CreditCardChargeRet"),
    ("BillPaymentCheck", "BillPaymentCheckQueryRq", "BillPaymentCheckRet"),
    ("JournalEntry", "JournalEntryQueryRq", "JournalEntryRet"),
]

# v0.9: the remaining transaction types, so large real files are complete.
# (type, request, Ret element, ask for line items). Each one is optional: if
# this QuickBooks edition rejects one, it is listed as a problem and skipped.
# Paycheques have no query in qbXML; they come in through the General Ledger.
MORE_TXN_TYPES: list[tuple[str, str, str, bool]] = [
    ("Deposit", "DepositQueryRq", "DepositRet", False),
    ("CreditCardCredit", "CreditCardCreditQueryRq", "CreditCardCreditRet", True),
    ("ItemReceipt", "ItemReceiptQueryRq", "ItemReceiptRet", True),
    ("InventoryAdjustment", "InventoryAdjustmentQueryRq", "InventoryAdjustmentRet", True),
    ("Transfer", "TransferQueryRq", "TransferRet", False),
    ("BillPaymentCreditCard", "BillPaymentCreditCardQueryRq", "BillPaymentCreditCardRet", False),
    ("SalesTaxPaymentCheck", "SalesTaxPaymentCheckQueryRq", "SalesTaxPaymentCheckRet", True),
    ("Charge", "ChargeQueryRq", "ChargeRet", False),
    ("ARRefundCreditCard", "ARRefundCreditCardQueryRq", "ARRefundCreditCardRet", False),
    # Not posted to the books (no effect on balances), kept for questions about them:
    ("Estimate", "EstimateQueryRq", "EstimateRet", True),
    ("SalesOrder", "SalesOrderQueryRq", "SalesOrderRet", True),
    ("PurchaseOrder", "PurchaseOrderQueryRq", "PurchaseOrderRet", True),
]
NON_POSTING_TYPES = frozenset({"Estimate", "SalesOrder", "PurchaseOrder"})
ALL_TXN_TYPES = [t for t, _, _ in TXN_TYPES] + [t for t, _, _, _ in MORE_TXN_TYPES]

LEDGER_FULL_REFRESH_DAYS = 30  # re-read every month this often (catches edited paycheques)
LEDGER_RECENT_MONTHS = 2       # always re-read the newest months


class TaskError(RuntimeError):
    pass


class SyncTask:
    label = "task"
    done = False
    failed = False
    optional = False
    records = 0

    def next_request(self, request_id: str) -> str:
        raise NotImplementedError

    def handle(self, rs: RsResult) -> None:
        raise NotImplementedError

    @property
    def skip(self) -> bool:
        """True if the task has nothing to ask QuickBooks."""
        return False


class SingleQueryTask(SyncTask):
    """Host and Company info: one request, one response."""

    def __init__(self, label: str, builder: Callable[[str], str], on_result: Callable[[RsResult], None]):
        self.label = label
        self._builder = builder
        self._on_result = on_result

    def next_request(self, request_id: str) -> str:
        return self._builder(request_id)

    def handle(self, rs: RsResult) -> None:
        self._on_result(rs)
        self.records = 1
        self.done = True


def _parse_qb_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def to_from_modified(value: str | None) -> str | None:
    """QuickBooks returns e.g. 2026-11-20T14:03:11-05:00 (local time + offset).
    For FromModifiedDate we send the same local time without the offset,
    which QuickBooks interprets in its own (identical) local time zone."""
    if not value or len(value) < 19:
        return None
    candidate = value[:19]
    return candidate if _parse_qb_time(candidate) else None


class PagedSyncTask(SyncTask):
    """Shared logic for iterator-paged list and transaction syncs."""

    state_key = ""

    def __init__(self, db: Database, company_file: str, use_iterator: bool, page_size: int):
        self.db = db
        self.company_file = company_file
        self.use_iterator = use_iterator
        self.page_size = page_size
        self.iterator_id: str | None = None
        self.max_modified: tuple[datetime, str] | None = None
        self.seen: set[str] = set()
        state = db.get_sync_state(company_file, self.state_key)
        self.from_modified = to_from_modified(state["last_time_modified"]) if state else None
        self.mode = "incremental" if self.from_modified else "full"

    # subclasses: build request, store a page, sweep after a full sync
    def _request(self, request_id: str, iterator: str | None) -> str:
        raise NotImplementedError

    def _store(self, rs: RsResult) -> list[dict]:
        raise NotImplementedError

    def _sweep(self) -> int:
        return 0

    def next_request(self, request_id: str) -> str:
        if not self.use_iterator:
            return self._request(request_id, None)
        return self._request(request_id, "Start" if self.iterator_id is None else "Continue")

    def _track(self, rows: list[dict], id_key: str) -> None:
        for row in rows:
            if row.get(id_key):
                self.seen.add(row[id_key])
            parsed = _parse_qb_time(row.get("time_modified"))
            if parsed is None:
                continue
            try:
                newer = self.max_modified is None or parsed > self.max_modified[0]
            except TypeError:  # mix of offset-aware and naive values
                newer = False
            if newer:
                self.max_modified = (parsed, row["time_modified"])

    def handle(self, rs: RsResult) -> None:
        self.records += len(self._store(rs))

        remaining = rs.element.get("iteratorRemainingCount")
        if self.use_iterator and rs.status_code != "1" and remaining not in (None, "0"):
            self.iterator_id = rs.element.get("iteratorID") or self.iterator_id
            if not self.iterator_id:
                raise TaskError(f"{self.label}: QuickBooks did not return an iteratorID")
            log.info("%s: %s received so far, %s remaining", self.label, self.records, remaining)
            return

        removed = self._sweep() if self.mode == "full" else 0
        self.done = True
        self.db.save_sync_state(
            self.company_file, self.state_key,
            self.max_modified[1] if self.max_modified else None,
            self.mode, self.records,
        )
        log.info("%s: %s sync finished, %s record(s)%s", self.label, self.mode, self.records,
                 f", {removed} removed (no longer in QuickBooks)" if removed else "")


class ListSyncTask(PagedSyncTask):
    def __init__(self, *, entity: str, rq_name: str, ret_name: str, parser: Callable,
                 use_iterator: bool, db: Database, company_file: str, page_size: int = PAGE_SIZE):
        self.optional = entity in ("items", "sales_reps", "tax_codes")  # newer lists; never stop a sync
        self.entity = entity
        self.state_key = entity
        self.label = entity.replace("_", " ").capitalize()
        self.rq_name = rq_name
        self.ret_name = ret_name
        self.parser = parser
        super().__init__(db, company_file, use_iterator, page_size)

    def _request(self, request_id: str, iterator: str | None) -> str:
        return qbreq.list_query(
            self.rq_name, request_id,
            page_size=self.page_size if iterator else None,
            iterator=iterator, iterator_id=self.iterator_id if iterator == "Continue" else None,
            from_modified=self.from_modified,
        )

    def _store(self, rs: RsResult) -> list[dict]:
        rets = ([el for el in rs.element if el.tag.endswith("Ret")] if self.ret_name == "*"
                else rs.element.findall(self.ret_name))
        rows = [self.parser(ret) for ret in rets]
        if rows:
            self.db.upsert_list_rows(self.entity, self.company_file, rows)
            self._track(rows, "list_id")
        return rows

    def _sweep(self) -> int:
        gone = self.db.list_ids(self.entity, self.company_file) - self.seen
        return self.db.delete_list_rows(self.entity, self.company_file, gone) if gone else 0


class TxnSyncTask(PagedSyncTask):
    optional = True

    def __init__(self, *, txn_type: str, rq_name: str, ret_name: str, db: Database,
                 company_file: str, page_size: int = TXN_PAGE_SIZE, include_lines: bool = True):
        self.txn_type = txn_type
        self.include_lines = include_lines
        self.state_key = f"txn:{txn_type}"
        self.label = txn_type
        self.rq_name = rq_name
        self.ret_name = ret_name
        super().__init__(db, company_file, True, page_size)

    def _request(self, request_id: str, iterator: str | None) -> str:
        return qbreq.txn_query(
            self.rq_name, request_id, page_size=self.page_size, iterator=iterator or "Start",
            iterator_id=self.iterator_id if iterator == "Continue" else None,
            from_modified=self.from_modified, include_lines=self.include_lines,
        )

    def _store(self, rs: RsResult) -> list[dict]:
        parsed = [parse_txn_ret(ret) for ret in rs.element.findall(self.ret_name)]
        if parsed:
            self.db.upsert_transactions(self.company_file, self.txn_type, parsed)
            self._track([h for h, _ in parsed], "txn_id")
        return [h for h, _ in parsed]

    def _sweep(self) -> int:
        gone = self.db.txn_ids(self.company_file, self.txn_type) - self.seen
        if not gone:
            return 0
        return self.db.delete_transactions(self.company_file, [(self.txn_type, i) for i in gone])


class TxnDeletedTask(SyncTask):
    """Incremental runs only: remove transactions deleted in QuickBooks since
    the oldest transaction bookmark. (A full sync removes them by sweeping.)"""

    optional = True
    label = "Deleted transactions"

    def __init__(self, db: Database, company_file: str, types: list[str] | None = None,
                 label: str | None = None):
        self.db = db
        self.company_file = company_file
        refused = {k[len("deltype:"):] for k in db.unsupported(company_file) if k.startswith("deltype:")}
        self.types = [t for t in (types or [t for t, _, _ in TXN_TYPES]) if t not in refused]
        if label:
            self.label = label
        bookmarks = []
        for txn_type in self.types:
            state = db.get_sync_state(company_file, f"txn:{txn_type}")
            value = to_from_modified(state["last_time_modified"]) if state else None
            if value:
                bookmarks.append(value)
        self.from_deleted = min(bookmarks) if bookmarks else None

    @property
    def skip(self) -> bool:
        return self.from_deleted is None or not self.types

    def skip_failed_request(self, error: str = "") -> tuple[str, bool]:
        """QuickBooks names a type it doesn't know at this qbXML version (statusCode
        3110, e.g. "Transfer" at 13.0): drop it, remember that, and ask again."""
        m = re.search(r'enumerated value "(\w+)" in the field "TxnDelType"', error)
        if m and m.group(1) in self.types:
            bad = m.group(1)
            self.types.remove(bad)
            self.db.mark_unsupported(self.company_file, f"deltype:{bad}")
            if not self.types:
                self.done = True
                return f"{self.label}: no types left to check", True
            return f"{self.label}: QuickBooks doesn't track deletions of {bad} at this version; retrying without it", True
        self.failed = True
        self.done = True
        return self.label, False

    def next_request(self, request_id: str) -> str:
        return qbreq.txn_deleted_query(request_id, self.types, self.from_deleted)

    def handle(self, rs: RsResult) -> None:
        pairs = parse_txn_deleted(rs.element)
        if pairs:
            self.db.delete_transactions(self.company_file, pairs)
            log.info("Removed %s transaction(s) deleted in QuickBooks", len(pairs))
        self.records = len(pairs)
        self.done = True


def _month_starts(first: date, last: date) -> list[date]:
    months, d = [], date(first.year, first.month, 1)
    while d <= last:
        months.append(d)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return months


def _report_has_activity(rows: list[dict]) -> bool:
    from decimal import Decimal, InvalidOperation
    for r in rows:
        if r["row_kind"] == "TextRow" or not r.get("amount"):
            continue
        try:
            if Decimal(r["amount"]) != 0:
                return True
        except InvalidOperation:
            continue
    return False


PL_SCAN_FIRST_YEAR = 1980   # earliest year searched when activity is missing
PL_SCAN_LAST_YEAR = 2099


def _pl_accounts(rows: list[dict]) -> dict:
    """Leaf-account amounts of one P&L report, keyed by (section, account)."""
    from decimal import Decimal, InvalidOperation
    out: dict[tuple, Decimal] = {}
    for r in rows:
        if r["row_kind"] != "DataRow" or not r.get("amount"):
            continue
        try:
            amount = Decimal(r["amount"])
        except InvalidOperation:
            continue
        key = (r.get("section"), (r.get("label") or "").strip())
        out[key] = out.get(key, Decimal(0)) + amount
    return out


class ProfitLossTask(SyncTask):
    """QuickBooks' own Profit & Loss report.

    Step 1 (all time): the "All Transactions" P&L, stored as-is. It is the
    reference for "all time" questions and for checking that no year is missed.
    Step 2 (find years): one yearly report for each of the last
    PL_DISCOVERY_YEARS years, counted back from the later of today and the
    latest synced transaction. If those years don't add up to the all-time
    report (e.g. payroll dated decades earlier in a sample file), each decade
    from PL_SCAN_FIRST_YEAR to PL_SCAN_LAST_YEAR outside that window is checked,
    and every year inside a decade with activity is checked too.
    Step 3 (monthly): one report per month for the years that had activity,
    newest PL_MONTHS months at most. Every month is refreshed each sync because
    back-dated entries can change it.
    """

    optional = True
    label = "Profit & Loss"

    def __init__(self, db: Database, company_file: str, today: date | None = None):
        self.db = db
        self.company_file = company_file
        self.today = today or date.today()
        self.all_time_rows: list[dict] | None = None
        self.all_time_done = False
        self.queue: list[tuple[int, int]] | None = None   # (first year, last year) to check
        self.window: list[int] = []
        self.checked_years: set[int] = set()
        self.scanned = False
        self.active_years: list[int] = []
        self.year_rows: dict[int, list[dict]] = {}
        self.months: list[date] | None = None  # decided after discovery
        self.index = 0
        self.failed_reports: list[str] = []

    # ---- planning ----------------------------------------------------------------
    def _plan_years(self) -> None:
        if self.queue is not None:
            return
        _, last = self.db.txn_date_range(self.company_file)
        anchor = max(self.today, date.fromisoformat(last[:10])) if last else self.today
        self.window = list(range(anchor.year - PL_DISCOVERY_YEARS + 1, anchor.year + 1))
        self.queue = [(y, y) for y in self.window]

    def _years_explain_all_time(self) -> bool:
        """Do the active years add up to QuickBooks' all-time report?"""
        if not self.all_time_rows:
            return True  # nothing to compare with
        from decimal import Decimal
        found: dict[tuple, Decimal] = {}
        for rows in self.year_rows.values():
            for k, v in _pl_accounts(rows).items():
                found[k] = found.get(k, Decimal(0)) + v
        ref = _pl_accounts(self.all_time_rows)
        return all(abs(ref.get(k, Decimal(0)) - found.get(k, Decimal(0))) < Decimal("0.01")
                   for k in set(ref) | set(found))

    def _queue_decade_scan(self) -> None:
        self.scanned = True
        lo, hi = self.window[0], self.window[-1]
        blocks = []
        start = PL_SCAN_FIRST_YEAR
        while start < lo:
            blocks.append((start, min(start + 9, lo - 1)))
            start += 10
        start = hi + 1
        while start <= PL_SCAN_LAST_YEAR:
            blocks.append((start, min(start + 9, PL_SCAN_LAST_YEAR)))
            start += 10
        log.info("Profit & Loss: the last %s years do not add up to QuickBooks' all-time report; "
                 "checking %s other decade(s)", len(self.window), len(blocks))
        self.queue.extend(sorted(blocks, key=lambda b: -b[0]))  # newest first

    def _plan_months(self) -> None:
        months = [m for y in sorted(self.active_years) for m in _month_starts(date(y, 1, 1), date(y, 12, 1))]
        self.months = months[-PL_MONTHS:]
        # Years whose yearly report had no income or expense at all: record each
        # month as "no activity" so the chat can say so, instead of "no data".
        for y in self.window:
            if y in self.active_years:
                continue
            for m in _month_starts(date(y, 1, 1), date(y, 12, 1)):
                end = date(m.year, m.month, calendar.monthrange(m.year, m.month)[1])
                self.db.replace_pl_period(self.company_file, m.isoformat(), end.isoformat(),
                                          [{"row_kind": "NoActivity", "label":
                                            "QuickBooks yearly P&L showed no activity this year",
                                            "section": None, "amount": None}], None)
        if not self._years_explain_all_time():
            log.warning("Profit & Loss: found years still differ from QuickBooks' all-time report")
        log.info("Profit & Loss: activity found in %s; requesting %s month(s)",
                 ", ".join(map(str, sorted(self.active_years))) or "no year", len(self.months))

    @property
    def discovering(self) -> bool:
        self._plan_years()
        return bool(self.queue)

    def _period(self) -> tuple[str, str]:
        if self.discovering:
            a, b = self.queue[0]
            return f"{a}-01-01", f"{b}-12-31"
        m = self.months[self.index]
        end = date(m.year, m.month, calendar.monthrange(m.year, m.month)[1])
        return m.isoformat(), end.isoformat()

    # ---- requests -----------------------------------------------------------------
    def next_request(self, request_id: str) -> str:
        if not self.all_time_done:
            return qbreq.profit_and_loss_all_time_query(request_id)
        start, end = self._period()
        return qbreq.profit_and_loss_query(request_id, start, end)

    def _after_discovery_step(self) -> None:
        if self.queue:
            return
        if not self.scanned and not self._years_explain_all_time():
            self._queue_decade_scan()
            if self.queue:
                return
        self._plan_months()
        if not self.months:
            self.done = True

    def handle(self, rs: RsResult) -> None:
        rows, basis = parse_pl_report(rs.element)
        if not self.all_time_done:
            self.all_time_done = True
            self.all_time_rows = rows
            self.db.save_report(self.company_file, "profit_and_loss_all_time", "all", "", "",
                                ["Total"], [{**r, "values": {"Total": r["amount"]} if r["amount"] else {}}
                                            for r in rows], basis)
            return
        if self.discovering:
            a, b = self.queue.pop(0)
            if _report_has_activity(rows):
                if a == b:
                    self.active_years.append(a)
                    self.year_rows[a] = rows
                    if self.scanned and self._years_explain_all_time():
                        self.queue = [q for q in self.queue if q[0] == q[1]]  # stop the decade search
                else:  # a decade with activity: check each of its years
                    self.queue[0:0] = [(y, y) for y in range(b, a - 1, -1) if y not in self.checked_years]
            if a == b:
                self.checked_years.add(a)
            self._after_discovery_step()
            return
        start, end = self._period()
        self.db.replace_pl_period(self.company_file, start, end, rows, basis)
        self.records += 1
        self.index += 1
        if self.index >= len(self.months):
            self.done = True
            log.info("Profit & Loss: %s month(s) stored", self.records)

    def skip_failed_request(self, error: str = "") -> tuple[str, bool]:
        """If QuickBooks rejects the all-time report, carry on without it (the
        yearly search still runs). Any other rejected report stops this task."""
        if not self.all_time_done:
            self.all_time_done = True
            self.failed_reports.append("all-time Profit & Loss report")
            return "all-time Profit & Loss report", False
        self.failed = True
        self.done = True
        return "Profit & Loss", False


class VendorExpenseTask(SyncTask):
    """QuickBooks' own Expenses by Vendor Summary, one report per calendar year
    that had P&L activity (used to cross-check the chat's vendor expense figures)."""

    optional = True
    label = "Expenses by Vendor"

    def __init__(self, db: Database, company_file: str):
        self.db = db
        self.company_file = company_file
        self.years: list[int] | None = None
        self.index = 0

    def _plan(self) -> None:
        if self.years is None:
            self.years = self.db.pl_active_years(self.company_file)[-10:]

    @property
    def skip(self) -> bool:
        self._plan()
        return not self.years

    def next_request(self, request_id: str) -> str:
        self._plan()
        y = self.years[self.index]
        return qbreq.expense_by_vendor_query(request_id, f"{y}-01-01", f"{y}-12-31")

    def handle(self, rs: RsResult) -> None:
        rows, _ = parse_pl_report(rs.element)
        self.db.replace_vendor_expense_year(
            self.company_file, self.years[self.index],
            [{k: r[k] for k in ("row_kind", "label", "amount")} for r in rows])
        self.records += 1
        self.index += 1
        if self.index >= len(self.years):
            self.done = True


# (key, QuickBooks report type, kind). kind "as_of": one report at the latest date.
# kind "period": one for all time plus one per calendar year with activity.
REPORTS: list[tuple[str, str, str]] = [
    ("inventory_valuation", "InventoryValuationSummary", "as_of"),
    ("customer_balances", "CustomerBalanceSummary", "as_of"),
    ("vendor_balances", "VendorBalanceSummary", "as_of"),
    ("trial_balance", "TrialBalance", "all"),
    ("sales_by_item", "SalesByItemSummary", "period"),
    ("sales_by_customer", "SalesByCustomerSummary", "period"),
    ("sales_by_rep", "SalesByRepSummary", "period"),
    ("income_by_customer", "IncomeByCustomerSummary", "period"),
    ("purchases_by_item", "PurchaseByItemSummary", "period"),
    ("purchases_by_vendor", "PurchaseByVendorSummary", "period"),
    # v0.9
    ("ar_aging", "ARAgingSummary", "aging"),
    ("ap_aging", "APAgingSummary", "aging"),
    ("profit_and_loss_by_class", "ProfitAndLossByClass", "period"),
    ("profit_and_loss_by_job", "ProfitAndLossByJob", "period"),
    ("inventory_stock_status", "InventoryStockStatusByItem", "all"),  # needs a period, not one day
    ("sales_tax_liability", "SalesTaxLiability", "period"),
]
REPORT_YEARS = 5  # per-year copies of period reports for the most recent active years


class ReportsTask(SyncTask):
    """A library of QuickBooks' own summary reports, stored with all columns.
    If QuickBooks rejects one report (e.g. not available in this edition), that
    report is recorded as a problem and the others still run."""

    optional = True
    label = "QuickBooks reports"

    def __init__(self, db: Database, company_file: str, today: date | None = None,
                 unsupported: set[str] | None = None):
        self.db = db
        self.company_file = company_file
        self.today = today or date.today()
        self.unsupported = unsupported or set()
        self.plan: list[tuple[str, str, str, str, str]] | None = None
        self.index = 0
        self.failed_reports: list[str] = []
        self.no_summarize: set[str] = set()  # report types that rejected SummarizeColumnsBy

    def _plan(self) -> None:
        if self.plan is not None:
            return
        _, last = self.db.txn_date_range(self.company_file)
        anchor = max(self.today, date.fromisoformat(last[:10])) if last else self.today
        years = self.db.pl_active_years(self.company_file)
        first = f"{years[0]}-01-01" if years else f"{anchor.year}-01-01"
        end = anchor.isoformat()
        plan = []
        for key, rtype, kind in REPORTS:
            if f"report:{rtype}" in self.unsupported:
                continue
            if kind in ("as_of", "aging"):
                plan.append((key, rtype, "as_of", end, end))
            elif kind == "all":
                plan.append((key, rtype, "all", first, end))
            else:
                plan.append((key, rtype, "all", first, end))
                plan += [(key, rtype, str(y), f"{y}-01-01", f"{y}-12-31") for y in years[-REPORT_YEARS:]]
        self.plan = plan

    def next_request(self, request_id: str) -> str:
        self._plan()
        _, rtype, _, start, end = self.plan[self.index]
        if rtype in qbreq.AGING_REPORT_TYPES:
            return qbreq.aging_report_query(request_id, rtype, end)
        return qbreq.summary_report_query(request_id, rtype, start, end,
                                          False if rtype in self.no_summarize else None)

    def _advance(self) -> None:
        self.index += 1
        if self.index >= len(self.plan):
            self.done = True
            log.info("QuickBooks reports: %s stored, %s skipped", self.records, len(self.failed_reports))

    def handle(self, rs: RsResult) -> None:
        key, _, period, start, end = self.plan[self.index]
        columns, rows, basis = parse_report_generic(rs.element)
        self.db.save_report(self.company_file, key, period, start, end, columns, rows, basis)
        self.records += 1
        self._advance()

    def skip_failed_request(self, error: str = "") -> tuple[str, bool]:
        """Called when QuickBooks rejects the current report. If it objected to
        SummarizeColumnsBy, retry the same report once without it; otherwise skip
        just that report. Returns (description, retried)."""
        key, rtype, period, _, _ = self.plan[self.index]
        if "SummarizeColumnsBy" in error and rtype not in self.no_summarize:
            self.no_summarize.add(rtype)
            return f"{rtype} ({period}), retrying without SummarizeColumnsBy", True
        if "statusCode=1030" in error or "statusCode=510" in error:
            # not offered by this edition / can't be produced: drop every period of it
            self.db.mark_unsupported(self.company_file, f"report:{rtype}")
            self.plan = self.plan[:self.index] + [p for p in self.plan[self.index:] if p[1] != rtype]
            if self.index >= len(self.plan):
                self.done = True
            return f"{rtype} is not available in this QuickBooks edition; skipped from now on", True
        self.failed_reports.append(f"{rtype} ({period})")
        self._advance()
        return f"{rtype} ({period})", False


class BalanceSheetTask(SyncTask):
    """QuickBooks' own Balance Sheet report: as of the later of today and the
    latest transaction (i.e. everything), plus 31 December of each year that had
    P&L activity (for year-end comparisons). Runs after the P&L task."""

    optional = True
    label = "Balance Sheet"

    def __init__(self, db: Database, company_file: str, today: date | None = None):
        self.db = db
        self.company_file = company_file
        self.today = today or date.today()
        self.dates: list[str] | None = None
        self.index = 0

    def _plan(self) -> None:
        if self.dates is not None:
            return
        _, last = self.db.txn_date_range(self.company_file)
        anchor = max(self.today, date.fromisoformat(last[:10])) if last else self.today
        year_ends = [f"{y}-12-31" for y in self.db.pl_active_years(self.company_file)
                     if date(y, 12, 31) < anchor]
        self.dates = sorted(set(year_ends[-10:] + [anchor.isoformat()]))

    def next_request(self, request_id: str) -> str:
        self._plan()
        return qbreq.balance_sheet_query(request_id, self.dates[self.index])

    def handle(self, rs: RsResult) -> None:
        rows, basis = parse_pl_report(rs.element)  # same report layout as the P&L
        self.db.replace_bs(self.company_file, self.dates[self.index],
                           [{k: r[k] for k in ("row_kind", "label", "amount")} for r in rows], basis)
        self.records += 1
        self.index += 1
        if self.index >= len(self.dates):
            self.done = True
            log.info("Balance Sheet: %s report(s) stored", self.records)


def _shift_months(d: date, delta: int) -> date:
    total = d.year * 12 + (d.month - 1) + delta
    return date(total // 12, total % 12 + 1, 1)


class NameListTask(ListSyncTask):
    """Employees, classes or other names, all kept in the other_lists table."""

    def __init__(self, *, kind: str, rq_name: str, ret_name: str, db: Database, company_file: str):
        super().__init__(entity="other_lists", rq_name=rq_name, ret_name=ret_name, parser=parse_name_ret,
                         use_iterator=False, db=db, company_file=company_file)
        self.optional = True
        self.kind = kind
        self.label = {"employee": "Employees", "class": "Classes", "other name": "Other names"}[kind]
        # Each kind keeps its own bookmark (all three share one table). Load it
        # again now that the key is known; the base class read the table's key.
        self.state_key = f"names:{kind}"
        state = db.get_sync_state(company_file, self.state_key)
        self.from_modified = to_from_modified(state["last_time_modified"]) if state else None
        self.mode = "incremental" if self.from_modified else "full"

    def _sweep(self) -> int:
        with self.db.connect() as conn:
            ids = {r[0] for r in conn.execute("SELECT list_id FROM other_lists WHERE company_file = ? AND kind = ?",
                                              (self.company_file, self.kind))}
        gone = ids - self.seen
        return self.db.delete_list_rows("other_lists", self.company_file, gone) if gone else 0


class LedgerTask(SyncTask):
    """QuickBooks' General Ledger, one month per request, for every month of every
    year with activity, so lookups can use every posting line in the file
    (including paycheques, deposits, transfers and anything not synced as a
    transaction type).

    First sync: every month. Later syncs: months with transactions created or
    changed since the last ledger sync, the newest months, any month never read,
    and everything again every LEDGER_FULL_REFRESH_DAYS days (or after
    "Re-read everything"). If QuickBooks rejects the chosen columns, the report
    is asked for again with its default columns.
    """

    optional = True
    label = "General Ledger"
    MAX_FAILED_MONTHS = 3

    def __init__(self, db: Database, company_file: str, today: date | None = None):
        self.db = db
        self.company_file = company_file
        self.today = today or date.today()
        self.months: list[date] | None = None
        self.index = 0
        self.failed_reports: list[str] = []
        self.default_columns = False
        self.started_at = None

    def _plan(self) -> None:
        if self.months is not None:
            return
        from datetime import datetime, timezone, timedelta
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        first, last = self.db.txn_date_range(self.company_file)
        anchor = max(self.today, date.fromisoformat(last[:10])) if last else self.today
        years = set(self.db.pl_active_years(self.company_file))
        if first and last:
            years |= set(range(int(first[:4]), int(last[:4]) + 1))
        if not years:
            years = {anchor.year}
        months = [m for y in sorted(years) for m in _month_starts(date(y, 1, 1), date(y, 12, 1))
                  if m <= anchor]
        stored = {p["period_start"]: p for p in self.db.ledger_periods(self.company_file)}
        state = self.db.get_sync_state(self.company_file, "ledger")
        last_run = state["last_synced_at"] if state else None
        full = last_run is None or not stored
        if not full:
            oldest = min(p["synced_at"] for p in stored.values())
            full = datetime.fromisoformat(oldest) < datetime.now(timezone.utc) - timedelta(days=LEDGER_FULL_REFRESH_DAYS)
        if full:
            wanted = months
        else:
            changed = self.db.txn_months_modified_since(self.company_file, last_run)
            recent = {m.isoformat() for m in months[-LEDGER_RECENT_MONTHS:]}
            wanted = [m for m in months if m.isoformat() not in stored
                      or m.isoformat() in changed or m.isoformat() in recent]
        self.mode = "full" if full else "incremental"
        self.months = wanted
        log.info("General Ledger: %s month(s) to read (%s)", len(wanted), self.mode)
        if not wanted:
            self._finish()

    @property
    def skip(self) -> bool:
        self._plan()
        return not self.months

    def _period(self) -> tuple[str, str]:
        m = self.months[self.index]
        return m.isoformat(), date(m.year, m.month, calendar.monthrange(m.year, m.month)[1]).isoformat()

    def next_request(self, request_id: str) -> str:
        self._plan()
        start, end = self._period()
        return qbreq.detail_report_query(request_id, "GeneralLedger", start, end,
                                         None if self.default_columns else qbreq.LEDGER_COLUMNS)

    def _advance(self) -> None:
        self.index += 1
        if self.index >= len(self.months):
            self._finish()

    def _finish(self) -> None:
        self.done = True
        if not self.failed_reports:
            self.db.save_sync_state(self.company_file, "ledger", None, getattr(self, "mode", "full"), self.records)
            if self.started_at:  # bookmark = when this run started reading
                with self.db.connect() as conn:
                    conn.execute("UPDATE sync_state SET last_synced_at = ? WHERE company_file = ? AND entity = 'ledger'",
                                 (self.started_at, self.company_file))
        log.info("General Ledger: %s month(s) stored, %s skipped", self.records, len(self.failed_reports))

    def handle(self, rs: RsResult) -> None:
        start, end = self._period()
        rows = parse_ledger_report(rs.element)
        self.db.replace_ledger_period(self.company_file, start, end, rows)
        self.records += 1
        self._advance()

    def skip_failed_request(self, error: str = "") -> tuple[str, bool]:
        start, _ = self._period()
        if "statusCode=1030" in error:
            self.db.mark_unsupported(self.company_file, "report:GeneralLedger")
            self.done = True
            return "General Ledger is not available in this QuickBooks edition; skipped from now on", True
        if not self.default_columns:
            self.default_columns = True
            return f"General Ledger {start[:7]}, retrying with QuickBooks' default columns", True
        self.failed_reports.append(f"General Ledger ({start[:7]})")
        if len(self.failed_reports) >= self.MAX_FAILED_MONTHS:
            self.done = True
            return f"General Ledger ({start[:7]}); stopped after {len(self.failed_reports)} failed months", False
        self._advance()
        return f"General Ledger ({start[:7]})", False


def build_session_tasks(db: Database, company_file: str) -> list[SyncTask]:
    key = company_file or "(open company file)"

    def store_host(rs: RsResult) -> None:
        host = parse_host_ret(rs.element)
        if host:
            db.upsert_host(key, host)

    def store_company(rs: RsResult) -> None:
        company = parse_company_ret(rs.element)
        if company:
            db.upsert_company(key, company, run_id=None)

    tasks: list[SyncTask] = [
        SingleQueryTask("HostQuery", qbreq.host_query, store_host),
        SingleQueryTask("CompanyQuery", qbreq.company_query, store_company),
        # The chart of accounts is small; AccountQueryRq is sent without an iterator.
        ListSyncTask(entity="accounts", rq_name="AccountQueryRq", ret_name="AccountRet",
                     parser=parse_account_ret, use_iterator=False, db=db, company_file=key),
        ListSyncTask(entity="customers", rq_name="CustomerQueryRq", ret_name="CustomerRet",
                     parser=parse_customer_ret, use_iterator=True, db=db, company_file=key),
        ListSyncTask(entity="vendors", rq_name="VendorQueryRq", ret_name="VendorRet",
                     parser=parse_vendor_ret, use_iterator=True, db=db, company_file=key),
        # Items come back as several Ret types (ItemInventoryRet, ItemServiceRet, ...).
        ListSyncTask(entity="items", rq_name="ItemQueryRq", ret_name="*",
                     parser=parse_item_ret, use_iterator=False, db=db, company_file=key),
        ListSyncTask(entity="sales_reps", rq_name="SalesRepQueryRq", ret_name="SalesRepRet",
                     parser=parse_sales_rep_ret, use_iterator=False, db=db, company_file=key),
        ListSyncTask(entity="tax_codes", rq_name="SalesTaxCodeQueryRq", ret_name="SalesTaxCodeRet",
                     parser=parse_tax_code_ret, use_iterator=False, db=db, company_file=key),
        NameListTask(kind="employee", rq_name="EmployeeQueryRq", ret_name="EmployeeRet", db=db, company_file=key),
        NameListTask(kind="class", rq_name="ClassQueryRq", ret_name="ClassRet", db=db, company_file=key),
        NameListTask(kind="other name", rq_name="OtherNameQueryRq", ret_name="OtherNameRet", db=db,
                     company_file=key),
    ]
    # The deleted-transactions check must read bookmarks before this run moves them.
    unsupported = db.unsupported(key)  # requests this edition refused as unsupported earlier
    tasks = [t for t in tasks if getattr(t, "state_key", None) not in unsupported]
    more = [x for x in MORE_TXN_TYPES if f"txn:{x[0]}" not in unsupported]
    deleted = TxnDeletedTask(db, key)
    deleted_more = TxnDeletedTask(db, key, [t for t, _, _, _ in more], "Deleted transactions (more types)")
    tasks += [TxnSyncTask(txn_type=t, rq_name=rq, ret_name=ret, db=db, company_file=key)
              for t, rq, ret in TXN_TYPES]
    tasks += [TxnSyncTask(txn_type=t, rq_name=rq, ret_name=ret, db=db, company_file=key, include_lines=lines)
              for t, rq, ret, lines in more]
    tasks += [deleted]
    if more:
        tasks.append(deleted_more)
    tasks += [ProfitLossTask(db, key), VendorExpenseTask(db, key), BalanceSheetTask(db, key),
              ReportsTask(db, key, unsupported=unsupported)]
    if "report:GeneralLedger" not in unsupported:
        tasks.append(LedgerTask(db, key))
    return tasks
