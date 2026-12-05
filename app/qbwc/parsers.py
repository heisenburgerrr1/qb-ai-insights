"""Parse qbXML responses coming back from QuickBooks.

Fields are read defensively: anything missing stays None. We never invent
values. Money stays as the exact decimal string QuickBooks sent (converted
to Decimal only when calculating). Each list record also keeps its raw XML
so nothing is lost, including Canadian-specific tax fields not mapped yet.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from xml.etree.ElementTree import Element, tostring

from defusedxml import ElementTree as SafeET


@dataclass
class RsResult:
    name: str  # e.g. "CompanyQueryRs"
    request_id: str | None
    status_code: str | None
    status_severity: str | None
    status_message: str | None
    element: Element

    @property
    def ok(self) -> bool:
        # statusCode 0 = success; 1 = query matched no objects (still fine).
        return self.status_code in {"0", "1"} and self.status_severity != "Error"


def _strip_declarations(xml_text: str) -> str:
    return re.sub(r"<\?(xml|qbxml)[^>]*\?>", "", xml_text).strip()


def parse_response_set(xml_text: str) -> list[RsResult]:
    root = SafeET.fromstring(_strip_declarations(xml_text))
    results: list[RsResult] = []
    for msgs in root.iter("QBXMLMsgsRs"):
        for rs in msgs:
            results.append(
                RsResult(
                    name=rs.tag,
                    request_id=rs.get("requestID"),
                    status_code=rs.get("statusCode"),
                    status_severity=rs.get("statusSeverity"),
                    status_message=rs.get("statusMessage"),
                    element=rs,
                )
            )
    return results


def _text(el: Element | None, path: str) -> str | None:
    if el is None:
        return None
    value = el.findtext(path)
    return value.strip() if value is not None and value.strip() != "" else None


def _int(el: Element | None, path: str) -> int | None:
    value = _text(el, path)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _raw(el: Element) -> str:
    return tostring(el, encoding="unicode")


def _province(addr: Element | None) -> str | None:
    # US qbXML uses <State>; Canadian files may use <Province>.
    return _text(addr, "Province") or _text(addr, "State")


def parse_host_ret(rs: Element) -> dict | None:
    host = rs.find("HostRet")
    if host is None:
        return None
    versions = [v.text.strip() for v in host.findall("SupportedQBXMLVersion") if v.text]
    return {
        "product_name": _text(host, "ProductName"),
        "major_version": _text(host, "MajorVersion"),
        "minor_version": _text(host, "MinorVersion"),
        "country": _text(host, "Country"),
        "supported_qbxml_versions": ", ".join(versions) or None,
        "is_automatic_login": _text(host, "IsAutomaticLogin"),
        "qb_file_mode": _text(host, "QBFileMode"),
    }


def parse_company_ret(rs: Element) -> dict | None:
    company = rs.find("CompanyRet")
    if company is None:
        return None
    addr = company.find("Address")
    return {
        "company_name": _text(company, "CompanyName"),
        "legal_name": _text(company, "LegalCompanyName"),
        "is_sample_company": _text(company, "IsSampleCompany"),
        "addr_line1": _text(addr, "Addr1"),
        "city": _text(addr, "City"),
        "province": _province(addr),
        "postal_code": _text(addr, "PostalCode"),
        "country": _text(addr, "Country"),
        "phone": _text(company, "Phone"),
        "email": _text(company, "Email"),
        "first_month_fiscal_year": _text(company, "FirstMonthFiscalYear"),
    }


# ---- list records (Milestone 2) ----------------------------------------------

def parse_account_ret(ret: Element) -> dict:
    return {
        "list_id": _text(ret, "ListID"),
        "name": _text(ret, "Name"),
        "full_name": _text(ret, "FullName"),
        "is_active": _text(ret, "IsActive"),
        "parent_name": _text(ret, "ParentRef/FullName"),
        "sublevel": _int(ret, "Sublevel"),
        "account_type": _text(ret, "AccountType"),
        "special_account_type": _text(ret, "SpecialAccountType"),
        "account_number": _text(ret, "AccountNumber"),
        "description": _text(ret, "Desc"),
        "balance": _text(ret, "Balance"),
        "total_balance": _text(ret, "TotalBalance"),
        "currency": _text(ret, "CurrencyRef/FullName"),
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


def parse_customer_ret(ret: Element) -> dict:
    addr = ret.find("BillAddress")
    return {
        "list_id": _text(ret, "ListID"),
        "name": _text(ret, "Name"),
        "full_name": _text(ret, "FullName"),
        "is_active": _text(ret, "IsActive"),
        "parent_name": _text(ret, "ParentRef/FullName"),
        "sublevel": _int(ret, "Sublevel"),
        "company_name": _text(ret, "CompanyName"),
        "first_name": _text(ret, "FirstName"),
        "last_name": _text(ret, "LastName"),
        "city": _text(addr, "City"),
        "province": _province(addr),
        "postal_code": _text(addr, "PostalCode"),
        "country": _text(addr, "Country"),
        "phone": _text(ret, "Phone"),
        "email": _text(ret, "Email"),
        "customer_type": _text(ret, "CustomerTypeRef/FullName"),
        "terms": _text(ret, "TermsRef/FullName"),
        "sales_tax_code": _text(ret, "SalesTaxCodeRef/FullName"),
        "balance": _text(ret, "Balance"),
        "total_balance": _text(ret, "TotalBalance"),
        "currency": _text(ret, "CurrencyRef/FullName"),
        "job_status": _text(ret, "JobStatus"),
        "job_start_date": _text(ret, "JobStartDate"),
        "job_projected_end_date": _text(ret, "JobProjectedEndDate"),
        "job_end_date": _text(ret, "JobEndDate"),
        "job_description": _text(ret, "JobDesc"),
        "job_type": _text(ret, "JobTypeRef/FullName"),
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


def parse_vendor_ret(ret: Element) -> dict:
    addr = ret.find("VendorAddress")
    return {
        "list_id": _text(ret, "ListID"),
        "name": _text(ret, "Name"),
        "is_active": _text(ret, "IsActive"),
        "company_name": _text(ret, "CompanyName"),
        "city": _text(addr, "City"),
        "province": _province(addr),
        "postal_code": _text(addr, "PostalCode"),
        "country": _text(addr, "Country"),
        "phone": _text(ret, "Phone"),
        "email": _text(ret, "Email"),
        "vendor_type": _text(ret, "VendorTypeRef/FullName"),
        "terms": _text(ret, "TermsRef/FullName"),
        "balance": _text(ret, "Balance"),
        "currency": _text(ret, "CurrencyRef/FullName"),
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


# ---- transactions (Milestone 3) -------------------------------------------------

_ENTITY_PATHS = ("CustomerRef/FullName", "VendorRef/FullName", "PayeeEntityRef/FullName",
                 "EntityRef/FullName")
_ACCOUNT_PATHS = ("ARAccountRef/FullName", "APAccountRef/FullName", "DepositToAccountRef/FullName",
                  "BankAccountRef/FullName", "CreditCardAccountRef/FullName", "RefundFromAccountRef/FullName",
                  "TransferFromAccountRef/FullName", "AccountRef/FullName")
_LINE_KINDS = {
    "InvoiceLineRet": "sales", "SalesReceiptLineRet": "sales", "CreditMemoLineRet": "sales",
    "ExpenseLineRet": "expense", "ItemLineRet": "item",
    "JournalDebitLineRet": "debit", "JournalCreditLineRet": "credit",
    "AppliedToTxnRet": "applied", "RefundAppliedToTxnRet": "applied",
    # v0.9 transaction types
    "DepositLineRet": "deposit", "InventoryAdjustmentLineRet": "item",
    "EstimateLineRet": "sales", "SalesOrderLineRet": "sales", "PurchaseOrderLineRet": "item",
    "SalesTaxPaymentCheckLineRet": "tax_payment",
}


def _first(el: Element, paths: tuple[str, ...]) -> str | None:
    for p in paths:
        v = _text(el, p)
        if v is not None:
            return v
    return None


def _add_amounts(*values: str | None) -> str | None:
    from decimal import Decimal, InvalidOperation
    total, seen = Decimal(0), False
    for v in values:
        if v is None:
            continue
        try:
            total += Decimal(v)
            seen = True
        except InvalidOperation:
            return None
    return str(total) if seen else None


def _parse_line(line: Element, kind: str) -> dict:
    return {
        "line_kind": kind,
        "txn_line_id": _text(line, "TxnLineID"),
        "account_name": _text(line, "AccountRef/FullName"),
        "item_name": _text(line, "ItemRef/FullName"),
        "entity_name": _text(line, "CustomerRef/FullName") or _text(line, "EntityRef/FullName"),
        "description": _text(line, "Desc") or _text(line, "Memo")
                       or (f"{_text(line, 'TxnType')} {_text(line, 'RefNumber') or ''}".strip()
                           if kind == "applied" else None),
        "quantity": _text(line, "Quantity"),
        "rate": _text(line, "Rate") or _text(line, "Cost"),
        "amount": _text(line, "Amount"),
        "tax_code": _text(line, "SalesTaxCodeRef/FullName"),
        "class_name": _text(line, "ClassRef/FullName"),
        "applied_txn_id": _text(line, "TxnID") if kind == "applied" else None,
    }


def parse_txn_ret(ret: Element) -> tuple[dict, list[dict]]:
    """Map any supported *Ret transaction to (header, lines).

    The total is the field QuickBooks provides for that type (TotalAmount,
    AmountDue, CreditAmount, Amount). Invoices have no TotalAmount, so their
    total is Subtotal + SalesTaxTotal when both are present. Journal entries
    use the sum of their debit lines. Nothing is estimated.
    """
    lines: list[dict] = []
    for tag, kind in _LINE_KINDS.items():
        for line in ret.iter(tag):  # .iter also finds lines nested in group lines
            lines.append(_parse_line(line, kind))

    subtotal = _text(ret, "Subtotal")
    tax_total = _text(ret, "SalesTaxTotal")
    total = (_text(ret, "TotalAmount") or _text(ret, "AmountDue") or _text(ret, "CreditAmount")
             or _text(ret, "DepositTotal") or _text(ret, "Amount"))
    if total is None and subtotal is not None:
        total = _add_amounts(subtotal, tax_total)
    if total is None and ret.tag == "JournalEntryRet":
        total = _add_amounts(*[ln["amount"] for ln in lines if ln["line_kind"] == "debit"])

    header = {
        "txn_id": _text(ret, "TxnID"),
        "txn_number": _text(ret, "TxnNumber"),
        "txn_date": _text(ret, "TxnDate"),
        "ref_number": _text(ret, "RefNumber"),
        "entity_name": _first(ret, _ENTITY_PATHS),
        "account_name": _first(ret, _ACCOUNT_PATHS),
        "due_date": _text(ret, "DueDate"),
        "subtotal": subtotal,
        "tax_total": tax_total,
        "total_amount": total,
        "balance_remaining": (_text(ret, "BalanceRemaining") or _text(ret, "OpenAmount")
                              or _text(ret, "CreditRemaining")),
        "is_paid": _text(ret, "IsPaid"),
        "memo": _text(ret, "Memo"),
        "sales_rep": _text(ret, "SalesRepRef/FullName"),  # the rep's initials in QuickBooks
        "currency": _text(ret, "CurrencyRef/FullName"),
        "exchange_rate": _text(ret, "ExchangeRate"),
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }
    return header, lines


def parse_txn_deleted(rs: Element) -> list[tuple[str, str]]:
    out = []
    for ret in rs.findall("TxnDeletedRet"):
        t, i = _text(ret, "TxnDelType"), _text(ret, "TxnID")
        if t and i:
            out.append((t, i))
    return out


# ---- Profit & Loss report ------------------------------------------------------------

_SECTIONS = {
    "income": "Income",
    "cost of goods sold": "CostOfGoodsSold",
    "cost of sales": "CostOfGoodsSold",
    "expense": "Expense",
    "expenses": "Expense",
    "other income": "OtherIncome",
    "other expense": "OtherExpense",
    "other expenses": "OtherExpense",
}


def parse_pl_report(rs: Element) -> tuple[list[dict], str | None]:
    """Turn a GeneralSummaryReport (one total column) into rows.

    Each row keeps its kind (TextRow/DataRow/SubtotalRow/TotalRow), its label,
    the section it sits in (from the report's own section headings) and the
    amount. Leaf accounts are DataRows; totals are kept for cross-checking.
    """
    report = rs.find("ReportRet")
    if report is None:
        return [], None
    basis = _text(report, "ReportBasis")

    label_col, amount_col = "1", None
    for col in report.findall("ColDesc"):
        ctype = (_text(col, "ColType") or "").lower()
        if ctype == "label":
            label_col = col.get("colID", label_col)
        elif ctype in ("total", "amount"):
            amount_col = col.get("colID")  # last amount/total column wins
    data = report.find("ReportData")
    if data is None:
        return [], basis

    rows: list[dict] = []
    section: str | None = None
    for row in data:
        kind = row.tag
        if kind == "TextRow":
            label = row.get("value")
            mapped = _SECTIONS.get((label or "").strip().lower())
            if mapped:
                section = mapped
            rows.append({"row_kind": kind, "label": label, "section": mapped or section, "amount": None})
            continue
        cols = {c.get("colID"): c.get("value") for c in row.findall("ColData")}
        label = cols.get(label_col)
        if label is None:
            rd = row.find("RowData")
            label = rd.get("value") if rd is not None else None
        amount = cols.get(amount_col) if amount_col else None
        rows.append({"row_kind": kind, "label": label.strip() if label else label,
                     "section": section, "amount": amount})
    return rows, basis



# ---- items (Milestone 4) ---------------------------------------------------------------

def parse_item_ret(ret: Element) -> dict:
    """Any Item*Ret (ItemInventoryRet, ItemServiceRet, ItemNonInventoryRet, ...).
    Service / non-inventory / other-charge items keep their accounts under
    SalesOrPurchase (one account) or SalesAndPurchase (income + expense)."""
    item_type = ret.tag[4:-3] if ret.tag.startswith("Item") and ret.tag.endswith("Ret") else ret.tag
    sop = "SalesOrPurchase/"
    sap = "SalesAndPurchase/"
    one_account = _text(ret, sop + "AccountRef/FullName")
    return {
        "list_id": _text(ret, "ListID"),
        "item_type": item_type,
        "name": _text(ret, "Name"),
        "full_name": _text(ret, "FullName"),
        "is_active": _text(ret, "IsActive"),
        "parent_name": _text(ret, "ParentRef/FullName"),
        "sublevel": _int(ret, "Sublevel"),
        "description": (_text(ret, "SalesDesc") or _text(ret, sop + "Desc")
                        or _text(ret, sap + "SalesDesc") or _text(ret, "ItemDesc") or _text(ret, "Desc")),
        "sales_price": (_text(ret, "SalesPrice") or _text(ret, sop + "Price")
                        or _text(ret, sap + "SalesPrice")),
        "purchase_cost": _text(ret, "PurchaseCost") or _text(ret, sap + "PurchaseCost"),
        "income_account": (_text(ret, "IncomeAccountRef/FullName") or _text(ret, sap + "IncomeAccountRef/FullName")
                           or one_account),
        "expense_account": (_text(ret, "COGSAccountRef/FullName") or _text(ret, sap + "ExpenseAccountRef/FullName")
                            or one_account),
        "asset_account": _text(ret, "AssetAccountRef/FullName"),
        "quantity_on_hand": _text(ret, "QuantityOnHand"),
        "average_cost": _text(ret, "AverageCost"),
        "sales_tax_code": _text(ret, "SalesTaxCodeRef/FullName"),
        "tax_rate": _text(ret, "TaxRate"),                       # sales tax items only
        "tax_agency": _text(ret, "TaxVendorRef/FullName"),       # sales tax items only
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


def parse_tax_code_ret(ret: Element) -> dict:
    """SalesTaxCodeRet. Canadian files link each code to the sales/purchase tax
    items (GST, HST, PST, QST ...) that set the rate."""
    return {
        "list_id": _text(ret, "ListID"),
        "name": _text(ret, "Name"),
        "is_active": _text(ret, "IsActive"),
        "is_taxable": _text(ret, "IsTaxable"),
        "description": _text(ret, "Desc"),
        "sales_tax_item": _text(ret, "ItemSalesTaxRef/FullName"),
        "purchase_tax_item": _text(ret, "ItemPurchaseTaxRef/FullName"),
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


def parse_report_generic(rs: Element) -> tuple[list[str], list[dict], str | None]:
    """Any QuickBooks summary report, keeping ALL its columns.

    Returns (column titles, rows, basis). Each row: row_kind, label and a dict of
    column title -> value as QuickBooks sent it (exact strings, nothing computed).
    """
    report = rs.find("ReportRet")
    if report is None:
        return [], [], None
    basis = _text(report, "ReportBasis")
    label_col, cols, seen = None, [], set()
    for col in report.findall("ColDesc"):
        cid = col.get("colID")
        ctype = (_text(col, "ColType") or "").strip()
        titles = [t.get("value") for t in col.findall("ColTitle") if t.get("value")]
        if ctype.lower() == "label" and label_col is None:
            label_col = cid
            continue
        title = " ".join(titles).strip() or ctype or f"Column {cid}"
        if title in seen:
            title = f"{title} ({cid})"
        seen.add(title)
        cols.append((cid, title))
    label_col = label_col or "1"
    data = report.find("ReportData")
    rows: list[dict] = []
    for row in (data if data is not None else []):
        if row.tag == "TextRow":
            rows.append({"row_kind": "TextRow", "label": row.get("value"), "values": {}})
            continue
        vals = {c.get("colID"): c.get("value") for c in row.findall("ColData")}
        label = vals.get(label_col)
        if label is None:
            rd = row.find("RowData")
            label = rd.get("value") if rd is not None else None
        rows.append({"row_kind": row.tag, "label": label.strip() if label else label,
                     "values": {t: vals[c] for c, t in cols if vals.get(c) not in (None, "")}})
    return [t for _, t in cols], rows, basis


def parse_sales_rep_ret(ret: Element) -> dict:
    return {
        "list_id": _text(ret, "ListID"),
        "initial": _text(ret, "Initial"),
        "name": _text(ret, "SalesRepEntityRef/FullName"),
        "is_active": _text(ret, "IsActive"),
        "time_created": _text(ret, "TimeCreated"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


# ---- v0.9: other name lists and the General Ledger ----------------------------------------

def parse_name_ret(ret: Element) -> dict:
    """EmployeeRet, ClassRet or OtherNameRet: just what is needed to find a name."""
    kind = {"EmployeeRet": "employee", "ClassRet": "class", "OtherNameRet": "other name"}.get(ret.tag, ret.tag)
    return {
        "list_id": _text(ret, "ListID"),
        "kind": kind,
        "name": _text(ret, "Name"),
        "full_name": _text(ret, "FullName") or _text(ret, "Name"),
        "is_active": _text(ret, "IsActive"),
        "time_modified": _text(ret, "TimeModified"),
        "raw_xml": _raw(ret),
    }


# Report column titles QuickBooks shows, for reports that don't label ColType.
_LEDGER_TITLES = {"type": "TxnType", "date": "Date", "num": "RefNumber", "name": "Name", "memo": "Memo",
                  "account": "Account", "split": "SplitAccount", "class": "Class", "debit": "Debit",
                  "credit": "Credit", "amount": "Amount", "trans #": "TxnNumber"}
_LEDGER_FIELDS = {"TxnType": "txn_type", "Date": "txn_date", "RefNumber": "ref_number", "Name": "name",
                  "Memo": "memo", "Account": "account", "SplitAccount": "split_account", "Class": "class_name",
                  "Debit": "debit", "Credit": "credit", "Amount": "amount", "TxnID": "txn_id"}


def parse_ledger_report(rs: Element) -> list[dict]:
    """Every posting line of a General Ledger detail report.

    Columns are matched by their ColType (the IncludeColumn names) or, failing
    that, by their title. Account headings (TextRows) give the account when the
    report has no Account column. Totals, subtotals and balance rows are skipped.
    """
    report = rs.find("ReportRet")
    if report is None:
        return []
    by_col: dict[str, str] = {}
    for col in report.findall("ColDesc"):
        cid = col.get("colID")
        ctype = _text(col, "ColType") or ""
        title = ""
        for t in col.findall("ColTitle"):
            title = (t.get("value") or title).strip()
        key = ctype if ctype in _LEDGER_FIELDS else _LEDGER_TITLES.get(title.lower())
        if cid and key in _LEDGER_FIELDS:
            by_col[cid] = _LEDGER_FIELDS[key]
    data = report.find("ReportData")
    if data is None:
        return []
    rows, heading = [], None
    for row in data:
        if row.tag == "TextRow":
            heading = (row.get("value") or "").strip() or heading
            continue
        if row.tag != "DataRow":
            continue
        rec = {f: None for f in _LEDGER_FIELDS.values()}
        for c in row.findall("ColData"):
            field = by_col.get(c.get("colID"))
            if field:
                v = c.get("value")
                rec[field] = v.strip() if isinstance(v, str) else v
        if not rec["txn_type"] and not rec["txn_date"]:
            continue  # beginning-balance and similar rows
        rec["account"] = rec["account"] or heading
        for f in ("debit", "credit", "amount"):
            if rec[f] in ("", None):
                rec[f] = None
        rows.append(rec)
    return rows
