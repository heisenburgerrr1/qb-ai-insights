"""qbXML request builders and the read-only guard.

Every qbXML document this application sends to QuickBooks is built here and
checked by assert_read_only() immediately before it leaves the service.
The guard is an allowlist: a request type must be listed in
ALLOWED_REQUEST_TYPES *and* be a query (name ends in "QueryRq"). Anything
else (Add, Mod, Del, Void, ...) raises ReadOnlyViolation and is never sent.

The AI layer added in later milestones will never write qbXML; it will only
call predefined application functions that read from our own database.
"""
from __future__ import annotations

import re
from xml.sax.saxutils import escape

from defusedxml import ElementTree as SafeET

# Grows one milestone at a time. Only query requests may ever appear here.
ALLOWED_REQUEST_TYPES = frozenset(
    {
        "HostQueryRq",
        "CompanyQueryRq",
        "PreferencesQueryRq",
        # Milestone 2
        "AccountQueryRq",
        "CustomerQueryRq",
        "VendorQueryRq",
        # Milestone 3: transactions, deleted-transaction list, P&L report
        "InvoiceQueryRq",
        "SalesReceiptQueryRq",
        "CreditMemoQueryRq",
        "ReceivePaymentQueryRq",
        "BillQueryRq",
        "VendorCreditQueryRq",
        "CheckQueryRq",
        "CreditCardChargeQueryRq",
        "BillPaymentCheckQueryRq",
        "JournalEntryQueryRq",
        "TxnDeletedQueryRq",
        "GeneralSummaryReportQueryRq",
        # Milestone 4: items (inventory, service, non-inventory, ...) and sales reps
        "ItemQueryRq",
        "SalesRepQueryRq",
        "SalesTaxCodeQueryRq",
        # v0.9: complete data for large company files
        "DepositQueryRq",
        "CreditCardCreditQueryRq",
        "ItemReceiptQueryRq",
        "InventoryAdjustmentQueryRq",
        "TransferQueryRq",
        "BillPaymentCreditCardQueryRq",
        "SalesTaxPaymentCheckQueryRq",
        "ChargeQueryRq",
        "ARRefundCreditCardQueryRq",
        "EstimateQueryRq",
        "SalesOrderQueryRq",
        "PurchaseOrderQueryRq",
        "EmployeeQueryRq",
        "ClassQueryRq",
        "OtherNameQueryRq",
        "GeneralDetailReportQueryRq",
        "AgingReportQueryRq",
    }
)

_VERSION_RE = re.compile(r"^\d{1,2}\.\d{1,2}$")


class ReadOnlyViolation(RuntimeError):
    pass


def wrap_request_set(version: str, request_body: str) -> str:
    """Wrap one or more *Rq elements in a complete qbXML document."""
    if not _VERSION_RE.match(version):
        raise ValueError(f"Unexpected qbXML version format: {version!r}")
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<?qbxml version="{escape(version)}"?>'
        "<QBXML>"
        '<QBXMLMsgsRq onError="stopOnError">'
        f"{request_body}"
        "</QBXMLMsgsRq>"
        "</QBXML>"
    )


def host_query(request_id: str = "1") -> str:
    return f'<HostQueryRq requestID="{escape(request_id)}"/>'


def company_query(request_id: str = "1") -> str:
    return f'<CompanyQueryRq requestID="{escape(request_id)}"/>'


def preferences_query(request_id: str = "1") -> str:
    return f'<PreferencesQueryRq requestID="{escape(request_id)}"/>'


_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
_ITERATOR_ID_RE = re.compile(r"^\{?[0-9A-Fa-f-]{8,64}\}?$")


def list_query(
    rq_name: str,
    request_id: str,
    *,
    page_size: int | None = None,
    iterator: str | None = None,
    iterator_id: str | None = None,
    from_modified: str | None = None,
) -> str:
    """Build a list query (AccountQueryRq, CustomerQueryRq, VendorQueryRq).

    Element order follows the qbXML spec: MaxReturned, ActiveStatus,
    FromModifiedDate. With iterator="Continue" only MaxReturned is sent,
    because the filter was fixed when the iterator started.
    """
    if rq_name not in ALLOWED_REQUEST_TYPES:
        raise ReadOnlyViolation(f"{rq_name} is not allowlisted")
    attrs = f' requestID="{escape(request_id)}"'
    if iterator == "Start":
        attrs += ' iterator="Start"'
    elif iterator == "Continue":
        if not iterator_id or not _ITERATOR_ID_RE.match(iterator_id):
            raise ValueError(f"Bad iteratorID {iterator_id!r}")
        attrs += f' iterator="Continue" iteratorID="{escape(iterator_id)}"'
    elif iterator is not None:
        raise ValueError(f"Bad iterator value {iterator!r}")

    body = ""
    if page_size:
        body += f"<MaxReturned>{int(page_size)}</MaxReturned>"
    if iterator != "Continue":
        body += "<ActiveStatus>All</ActiveStatus>"
        if from_modified:
            if not _DATETIME_RE.match(from_modified):
                raise ValueError(f"Bad FromModifiedDate {from_modified!r}")
            body += f"<FromModifiedDate>{from_modified}</FromModifiedDate>"
    return f"<{rq_name}{attrs}>{body}</{rq_name}>"


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TXN_DEL_TYPES = frozenset({
    "Invoice", "SalesReceipt", "CreditMemo", "ReceivePayment", "Bill", "VendorCredit",
    "Check", "CreditCardCharge", "BillPaymentCheck", "JournalEntry",
    "Deposit", "CreditCardCredit", "ItemReceipt", "InventoryAdjustment", "Transfer",
    "BillPaymentCreditCard", "SalesTaxPaymentCheck", "Charge", "ARRefundCreditCard",
    "Estimate", "SalesOrder", "PurchaseOrder",
})


def _iterator_attrs(request_id: str, iterator: str | None, iterator_id: str | None) -> str:
    attrs = f' requestID="{escape(request_id)}"'
    if iterator == "Start":
        attrs += ' iterator="Start"'
    elif iterator == "Continue":
        if not iterator_id or not _ITERATOR_ID_RE.match(iterator_id):
            raise ValueError(f"Bad iteratorID {iterator_id!r}")
        attrs += f' iterator="Continue" iteratorID="{escape(iterator_id)}"'
    elif iterator is not None:
        raise ValueError(f"Bad iterator value {iterator!r}")
    return attrs


def txn_query(
    rq_name: str,
    request_id: str,
    *,
    page_size: int,
    iterator: str,
    iterator_id: str | None = None,
    from_modified: str | None = None,
    include_lines: bool = True,
) -> str:
    """Build a transaction query (InvoiceQueryRq, BillQueryRq, ...).

    Element order follows the qbXML spec: MaxReturned, ModifiedDateRangeFilter,
    IncludeLineItems. With iterator="Continue" the filters are omitted because
    they were fixed when the iterator started.
    """
    if rq_name not in ALLOWED_REQUEST_TYPES:
        raise ReadOnlyViolation(f"{rq_name} is not allowlisted")
    body = f"<MaxReturned>{int(page_size)}</MaxReturned>"
    if iterator == "Start":
        if from_modified:
            if not _DATETIME_RE.match(from_modified):
                raise ValueError(f"Bad FromModifiedDate {from_modified!r}")
            body += (f"<ModifiedDateRangeFilter><FromModifiedDate>{from_modified}"
                     "</FromModifiedDate></ModifiedDateRangeFilter>")
        if include_lines:
            body += "<IncludeLineItems>true</IncludeLineItems>"
    attrs = _iterator_attrs(request_id, iterator, iterator_id)
    return f"<{rq_name}{attrs}>{body}</{rq_name}>"


# Columns asked for in the General Ledger detail report (each posting line).
LEDGER_COLUMNS = ("TxnType", "Date", "RefNumber", "Name", "Memo", "Account", "SplitAccount",
                  "Class", "Debit", "Credit", "Amount", "TxnID")
DETAIL_REPORT_TYPES = frozenset({"GeneralLedger"})
AGING_REPORT_TYPES = frozenset({"ARAgingSummary", "APAgingSummary"})


def detail_report_query(request_id: str, report_type: str, from_date: str, to_date: str,
                        columns: tuple[str, ...] | None = LEDGER_COLUMNS) -> str:
    """QuickBooks detail report (one row per posting line) for one period.
    Element order per the qbXML spec: type, ReportPeriod, ..., IncludeColumn."""
    if report_type not in DETAIL_REPORT_TYPES:
        raise ValueError(f"Detail report {report_type!r} is not allowlisted")
    for d in (from_date, to_date):
        if not _DATE_RE.match(d):
            raise ValueError(f"Bad report date {d!r}")
    cols = "".join(f"<IncludeColumn>{c}</IncludeColumn>" for c in (columns or ()))
    return (f'<GeneralDetailReportQueryRq requestID="{escape(request_id)}">'
            f"<GeneralDetailReportType>{report_type}</GeneralDetailReportType>"
            f"<ReportPeriod><FromReportDate>{from_date}</FromReportDate>"
            f"<ToReportDate>{to_date}</ToReportDate></ReportPeriod>"
            f"{cols}</GeneralDetailReportQueryRq>")


def aging_report_query(request_id: str, report_type: str, as_of: str) -> str:
    """Accounts receivable / payable aging as of a date (QuickBooks' own buckets)."""
    if report_type not in AGING_REPORT_TYPES:
        raise ValueError(f"Aging report {report_type!r} is not allowlisted")
    if not _DATE_RE.match(as_of):
        raise ValueError(f"Bad report date {as_of!r}")
    return (f'<AgingReportQueryRq requestID="{escape(request_id)}">'
            f"<AgingReportType>{report_type}</AgingReportType>"
            f"<ReportPeriod><ToReportDate>{as_of}</ToReportDate></ReportPeriod>"
            "</AgingReportQueryRq>")


def txn_deleted_query(request_id: str, txn_types: list[str], from_deleted: str) -> str:
    """List transactions deleted in QuickBooks since from_deleted."""
    bad = set(txn_types) - _TXN_DEL_TYPES
    if bad or not txn_types:
        raise ValueError(f"Bad TxnDelType values {sorted(bad) or txn_types}")
    if not _DATETIME_RE.match(from_deleted):
        raise ValueError(f"Bad FromDeletedDate {from_deleted!r}")
    types = "".join(f"<TxnDelType>{t}</TxnDelType>" for t in txn_types)
    return (f'<TxnDeletedQueryRq requestID="{escape(request_id)}">{types}'
            f"<DeletedDateRangeFilter><FromDeletedDate>{from_deleted}</FromDeletedDate>"
            "</DeletedDateRangeFilter></TxnDeletedQueryRq>")


def profit_and_loss_query(request_id: str, from_date: str, to_date: str) -> str:
    """QuickBooks' own Profit & Loss (standard) report for one period, one total
    column. Uses the company's default report basis (normally accrual)."""
    for d in (from_date, to_date):
        if not _DATE_RE.match(d):
            raise ValueError(f"Bad report date {d!r}")
    return (f'<GeneralSummaryReportQueryRq requestID="{escape(request_id)}">'
            "<GeneralSummaryReportType>ProfitAndLossStandard</GeneralSummaryReportType>"
            f"<ReportPeriod><FromReportDate>{from_date}</FromReportDate>"
            f"<ToReportDate>{to_date}</ToReportDate></ReportPeriod>"
            "<SummarizeColumnsBy>TotalOnly</SummarizeColumnsBy>"
            "</GeneralSummaryReportQueryRq>")


def profit_and_loss_all_time_query(request_id: str) -> str:
    """QuickBooks' Profit & Loss for all dates (the "All Transactions" report)."""
    return (f'<GeneralSummaryReportQueryRq requestID="{escape(request_id)}">'
            "<GeneralSummaryReportType>ProfitAndLossStandard</GeneralSummaryReportType>"
            "<ReportDateMacro>All</ReportDateMacro>"
            "<SummarizeColumnsBy>TotalOnly</SummarizeColumnsBy>"
            "</GeneralSummaryReportQueryRq>")


# QuickBooks summary reports this app may request (all read-only report queries).
REPORT_TYPES = frozenset({
    "ProfitAndLossStandard", "BalanceSheetStandard", "ExpenseByVendorSummary",
    "InventoryValuationSummary", "SalesByItemSummary", "SalesByCustomerSummary",
    "PurchaseByItemSummary", "PurchaseByVendorSummary", "IncomeByCustomerSummary",
    "CustomerBalanceSummary", "VendorBalanceSummary", "TrialBalance", "SalesByRepSummary",
    "ProfitAndLossByClass", "ProfitAndLossByJob", "InventoryStockStatusByItem", "SalesTaxLiability",
})


# Reports with fixed columns: QuickBooks rejects SummarizeColumnsBy for them
# (statusCode 3151, confirmed for InventoryValuationSummary on Enterprise 2024 CA).
NO_COLUMN_SUMMARY = frozenset({"InventoryValuationSummary"})


def summary_report_query(request_id: str, report_type: str, from_date: str, to_date: str,
                         summarize_columns: bool | None = None) -> str:
    """Any allowlisted QuickBooks summary report for one period (all of the
    report's own columns are returned)."""
    if report_type not in REPORT_TYPES:
        raise ValueError(f"Report type {report_type!r} is not allowlisted")
    for d in (from_date, to_date):
        if not _DATE_RE.match(d):
            raise ValueError(f"Bad report date {d!r}")
    if summarize_columns is None:
        summarize_columns = report_type not in NO_COLUMN_SUMMARY
    return (f'<GeneralSummaryReportQueryRq requestID="{escape(request_id)}">'
            f"<GeneralSummaryReportType>{report_type}</GeneralSummaryReportType>"
            f"<ReportPeriod><FromReportDate>{from_date}</FromReportDate>"
            f"<ToReportDate>{to_date}</ToReportDate></ReportPeriod>"
            + ("<SummarizeColumnsBy>TotalOnly</SummarizeColumnsBy>" if summarize_columns else "")
            + "</GeneralSummaryReportQueryRq>")


def expense_by_vendor_query(request_id: str, from_date: str, to_date: str) -> str:
    """QuickBooks' own Expenses by Vendor Summary report for one period."""
    for d in (from_date, to_date):
        if not _DATE_RE.match(d):
            raise ValueError(f"Bad report date {d!r}")
    return (f'<GeneralSummaryReportQueryRq requestID="{escape(request_id)}">'
            "<GeneralSummaryReportType>ExpenseByVendorSummary</GeneralSummaryReportType>"
            f"<ReportPeriod><FromReportDate>{from_date}</FromReportDate>"
            f"<ToReportDate>{to_date}</ToReportDate></ReportPeriod>"
            "<SummarizeColumnsBy>TotalOnly</SummarizeColumnsBy>"
            "</GeneralSummaryReportQueryRq>")


def balance_sheet_query(request_id: str, as_of: str) -> str:
    """QuickBooks' own Balance Sheet (standard) report as of one date, one total
    column, in the company's home currency."""
    if not _DATE_RE.match(as_of):
        raise ValueError(f"Bad report date {as_of!r}")
    return (f'<GeneralSummaryReportQueryRq requestID="{escape(request_id)}">'
            "<GeneralSummaryReportType>BalanceSheetStandard</GeneralSummaryReportType>"
            f"<ReportPeriod><FromReportDate>{as_of}</FromReportDate>"
            f"<ToReportDate>{as_of}</ToReportDate></ReportPeriod>"
            "<SummarizeColumnsBy>TotalOnly</SummarizeColumnsBy>"
            "</GeneralSummaryReportQueryRq>")


def _strip_declarations(xml_text: str) -> str:
    # Remove <?xml ...?> and <?qbxml ...?> so the text parses as a plain str.
    return re.sub(r"<\?(xml|qbxml)[^>]*\?>", "", xml_text).strip()


def assert_read_only(qbxml: str) -> list[str]:
    """Raise ReadOnlyViolation unless every request in the document is an
    allowlisted query. Returns the request type names on success."""
    try:
        root = SafeET.fromstring(_strip_declarations(qbxml))
    except Exception as exc:
        raise ReadOnlyViolation(f"Outgoing qbXML did not parse: {exc}") from exc

    if root.tag != "QBXML":
        raise ReadOnlyViolation(f"Unexpected root element {root.tag!r}")

    names: list[str] = []
    for msgs in root:
        if msgs.tag != "QBXMLMsgsRq":
            raise ReadOnlyViolation(f"Unexpected message set {msgs.tag!r}")
        for request in msgs:
            name = request.tag
            if not name.endswith("QueryRq") or name not in ALLOWED_REQUEST_TYPES:
                raise ReadOnlyViolation(f"Blocked non-allowlisted request {name!r}")
            names.append(name)

    if not names:
        raise ReadOnlyViolation("qbXML document contains no requests")
    return names
