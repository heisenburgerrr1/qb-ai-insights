"""Protocol tests against a simulated Web Connector (see tests/qbwc_sim.py)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.qbwc.requests import assert_read_only

from . import qbwc_sim as sim
from .qbwc_sim import envelope, result

PASSWORD = "test-password-123"


def make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(qbwc_username="qbwc_user", qbwc_password=PASSWORD, port=0,
                data_dir=tmp_path / "data", log_dir=tmp_path / "logs",
                qbxml_version="13.0", save_raw_xml=True)
    base.update(overrides)
    return Settings(**base)


@pytest.fixture()
def client(tmp_path: Path):
    return TestClient(create_app(make_settings(tmp_path)))


def call(client, method, **params):
    r = client.post("/qbwc", content=envelope(method, **params),
                    headers={"Content-Type": "text/xml; charset=utf-8",
                             "SOAPAction": f'"http://developer.intuit.com/{method}"'})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/xml")
    return result(r.content, method)


def login(client, password=PASSWORD):
    return call(client, "authenticate", strUserName="qbwc_user", strPassword=password)


def send(client, ticket, **extra):
    params = dict(ticket=ticket, strHCPResponse="", strCompanyFileName=r"C:\QB DATA\Sample.QBW",
                  qbXMLCountry="US", qbXMLMajorVers="16", qbXMLMinorVers="0")
    params.update(extra)
    return call(client, "sendRequestXML", **params)


def request_type(qbxml: str) -> str:
    return re.search(r"<(\w+QueryRq)\b", qbxml).group(1)


from app.qbwc.sync_tasks import MORE_TXN_TYPES  # noqa: E402

MORE_TXN_RQ = {rq for _, rq, _, _ in MORE_TXN_TYPES}


def txn_and_report_responder(qbxml: str) -> str | None:
    rq = request_type(qbxml)
    if rq == "InvoiceQueryRq":
        return sim.SIM_INVOICES_P2 if 'iterator="Continue"' in qbxml else sim.SIM_INVOICES_P1
    if rq in sim.SIM_TXN_RESPONSES:
        return sim.SIM_TXN_RESPONSES[rq]
    if rq == "CreditCardChargeQueryRq":
        return sim.no_match("CreditCardChargeQueryRs")
    if rq == "ItemQueryRq":
        return sim.SIM_ITEMS
    if rq == "SalesRepQueryRq":
        return sim.SIM_SALES_REPS
    if rq == "SalesTaxCodeQueryRq":
        return sim.SIM_TAX_CODES
    if rq == "GeneralSummaryReportQueryRq" and not any(
            t in qbxml for t in ("BalanceSheetStandard", "ExpenseByVendorSummary", "ProfitAndLossStandard")):
        return sim.sim_generic_report(qbxml)
    if rq == "GeneralSummaryReportQueryRq" and "BalanceSheetStandard" in qbxml:
        return sim.sim_bs()
    if rq == "GeneralSummaryReportQueryRq" and "ExpenseByVendorSummary" in qbxml:
        if "<FromReportDate>2026-01-01<" in qbxml:
            return sim.sim_vendor_expense([("Arena Corp", "1800.00"), ("Puck Supply", "50.00")], "1850.00")
        return sim.sim_vendor_expense([], "0.00")
    if rq == "GeneralSummaryReportQueryRq" and "<ReportDateMacro>All<" in qbxml:
        return sim.sim_all_time_pl()
    if rq == "GeneralSummaryReportQueryRq":
        start = re.search(r"<FromReportDate>([\d-]+)<", qbxml).group(1)
        end = re.search(r"<ToReportDate>([\d-]+)<", qbxml).group(1)
        return sim.sim_report_for(start, end)
    if rq == "EmployeeQueryRq":
        return sim.SIM_EMPLOYEES
    if rq == "ClassQueryRq":
        return sim.SIM_CLASSES
    if rq == "OtherNameQueryRq":
        return sim.no_match("OtherNameQueryRs")
    if rq == "DepositQueryRq":
        return sim.SIM_DEPOSITS
    if rq in MORE_TXN_RQ:
        return sim.no_match(rq[:-2] + "Rs")
    if rq == "GeneralDetailReportQueryRq":
        return sim.sim_ledger(re.search(r"<FromReportDate>([\d-]+)<", qbxml).group(1))
    if rq == "AgingReportQueryRq":
        return sim.sim_aging(re.search(r"<AgingReportType>(\w+)<", qbxml).group(1))
    if rq == "TxnDeletedQueryRq":
        return sim._wrap('<TxnDeletedQueryRs requestID="1" statusCode="0" statusSeverity="Info">'
                         '<TxnDeletedRet><TxnDelType>Bill</TxnDelType><TxnID>T-B3</TxnID>'
                         '</TxnDeletedRet></TxnDeletedQueryRs>')
    return None


def full_responder(qbxml: str) -> str:
    rq = request_type(qbxml)
    if rq == "HostQueryRq":
        return sim.SIM_HOST_RS
    if rq == "CompanyQueryRq":
        return sim.SIM_COMPANY_RS
    if rq == "AccountQueryRq":
        return sim.SIM_ACCOUNTS_RS
    if rq == "CustomerQueryRq":
        if 'iterator="Continue"' in qbxml:
            assert 'iteratorID="{11111111-2222-3333-4444-555555555555}"' in qbxml
            return sim.SIM_CUSTOMERS_PAGE2
        return sim.SIM_CUSTOMERS_PAGE1
    if rq == "VendorQueryRq":
        return sim.SIM_VENDORS_RS
    other = txn_and_report_responder(qbxml)
    if other is not None:
        return other
    raise AssertionError(rq)


def run_session(client, responder, sent: list | None = None):
    ticket, status = login(client)
    assert status == ""
    pct = None
    for _ in range(1000):
        req = send(client, ticket)
        assert req, call(client, "getLastError", ticket=ticket)
        assert_read_only(req)  # every request that leaves the service is read-only
        if sent is not None:
            sent.append(req)
        pct = int(call(client, "receiveResponseXML", ticket=ticket, response=responder(req),
                       hresult="", message=""))
        if pct == 100 or pct < 0:
            break
    closing = call(client, "closeConnection", ticket=ticket)
    return pct, closing


def counts(client):
    return {x["entity"]: x for x in client.get("/api/status").json()["lists"]}


# ---- handshake / auth -------------------------------------------------------------

def test_version_handshake(client):
    assert "QB AI Insights" in call(client, "serverVersion")
    assert call(client, "clientVersion", strVersion="34.0.10022.96") == ""


def test_wrong_password_is_rejected(client):
    _, status = login(client, password="wrong")
    assert status == "nvu"
    assert client.get("/api/status").json()["recent_runs"][0]["status"] == "rejected"


# ---- Milestone 2 sync ------------------------------------------------------------------

def test_full_sync_pages_and_stores_lists(client):
    sent = []
    pct, closing = run_session(client, full_responder, sent)
    assert pct == 100
    assert closing == "OK - synced Accounts 3, Customers 4, Vendors 2, transactions 14."
    assert counts(client)["items"]["records"] == 5
    assert [request_type(r) for r in sent][:6] == [
        "HostQueryRq", "CompanyQueryRq", "AccountQueryRq", "CustomerQueryRq", "CustomerQueryRq",
        "VendorQueryRq"]
    # full sync: no deleted-transactions check; P&L = 10 yearly discovery reports,
    # then 24 monthly reports for the two years with activity (2025, 2026)
    assert "TxnDeletedQueryRq" not in [request_type(r) for r in sent]
    assert sum("ProfitAndLossStandard" in r for r in sent) == 1 + 10 + 24  # all time, years, months
    bs = [r for r in sent if "BalanceSheetStandard" in r]
    assert len(bs) >= 2
    assert "InventoryValuationSummary" in "".join(sent) and "ItemQueryRq" in "".join(sent)
    assert "<ToReportDate>2025-12-31</ToReportDate>" in bs[0]  # year-end of an active year
    start = sent[3]
    assert 'iterator="Start"' in start and "<MaxReturned>100</MaxReturned>" in start
    assert "<ActiveStatus>All</ActiveStatus>" in start and "FromModifiedDate" not in start
    assert 'iterator="Continue"' in sent[4] and "ActiveStatus" not in sent[4]
    assert "iterator" not in sent[2]  # accounts: single request

    c = counts(client)
    assert (c["accounts"]["records"], c["customers"]["records"], c["vendors"]["records"]) == (3, 4, 2)
    assert c["customers"]["last_time_modified"] == "2026-11-23T08:00:00-05:00"
    assert c["customers"]["last_mode"] == "full"

    s = client.get("/api/status").json()
    assert s["recent_runs"][0]["status"] == "success"
    assert s["companies"][0]["company_name"] == "SIMULATED Sample Co & Sons"
    assert 'id="view-status"' in client.get("/status").text  # the web app serves every view


def test_incremental_sync_updates_without_duplicates(client):
    run_session(client, full_responder)
    sent = []

    def incremental(qbxml: str) -> str:
        rq = request_type(qbxml)
        if rq == "CustomerQueryRq":
            assert "<FromModifiedDate>2026-11-23T08:00:00</FromModifiedDate>" in qbxml
            return sim.SIM_CUSTOMERS_INCREMENTAL
        if rq == "AccountQueryRq":
            assert "<FromModifiedDate>2026-11-21T10:00:00</FromModifiedDate>" in qbxml
            return sim.no_match("AccountQueryRs")
        if rq == "VendorQueryRq":
            return sim.no_match("VendorQueryRs")
        if rq == "ItemQueryRq":
            assert "<FromModifiedDate>2026-10-04T09:00:00</FromModifiedDate>" in qbxml
            return sim.no_match("ItemQueryRs")
        if rq in ("SalesRepQueryRq", "SalesTaxCodeQueryRq", "OtherNameQueryRq"):
            return sim.no_match(rq[:-2] + "s")
        if rq in ("EmployeeQueryRq", "ClassQueryRq"):  # lists: bookmark from the first run
            assert "<FromModifiedDate>2026-01-01T09:00:00</FromModifiedDate>" in qbxml, rq
            return sim.no_match(rq[:-2] + "s")
        if rq in MORE_TXN_RQ and rq != "DepositQueryRq":  # no records on the first run: no bookmark
            return sim.no_match(rq[:-2] + "s")
        if rq.endswith("QueryRq") and rq not in ("HostQueryRq", "CompanyQueryRq",
                                                   "GeneralSummaryReportQueryRq", "TxnDeletedQueryRq",
                                                   "AgingReportQueryRq", "GeneralDetailReportQueryRq"):
            if rq != "CreditCardChargeQueryRq":  # had no records, so no bookmark yet
                assert "<ModifiedDateRangeFilter><FromModifiedDate>" in qbxml, rq
            return sim.no_match(rq[:-2] + "s")
        return full_responder(qbxml)

    pct, _ = run_session(client, incremental, sent)
    assert pct == 100
    c = counts(client)
    assert c["customers"]["records"] == 4  # updated in place, no duplicate
    assert c["customers"]["last_mode"] == "incremental"
    assert c["customers"]["records_last_run"] == 1
    assert c["customers"]["last_time_modified"] == "2026-11-25T08:00:00-05:00"
    assert c["accounts"]["last_time_modified"] == "2026-11-21T10:00:00-05:00"  # kept

    db = client.app.state.db
    with db.connect() as conn:
        row = conn.execute("SELECT balance FROM customers WHERE list_id='C2'").fetchone()
    assert row["balance"] == "0.00"


def test_full_resync_button(client):
    run_session(client, full_responder)
    r = client.post("/api/sync/full-next", follow_redirects=False)
    assert r.status_code == 303
    sent = []
    run_session(client, full_responder, sent)
    assert all("FromModifiedDate" not in q for q in sent)


# ---- errors ---------------------------------------------------------------------------

def test_older_quickbooks_gets_older_qbxml_version(client):
    ticket, _ = login(client)
    req = send(client, ticket, qbXMLMajorVers="8", qbXMLMinorVers="0")
    assert '<?qbxml version="8.0"?>' in req


def test_quickbooks_status_error_is_reported(client):
    ticket, _ = login(client)
    send(client, ticket)
    call(client, "receiveResponseXML", ticket=ticket, response=sim.SIM_HOST_RS, hresult="", message="")
    send(client, ticket)
    assert int(call(client, "receiveResponseXML", ticket=ticket, response=sim.SIM_ERROR_RS,
                    hresult="", message="")) < 0
    assert "3250" in call(client, "getLastError", ticket=ticket)
    call(client, "closeConnection", ticket=ticket)
    assert client.get("/api/status").json()["recent_runs"][0]["status"] == "error"


def test_hresult_error_is_reported(client):
    ticket, _ = login(client)
    send(client, ticket)
    assert int(call(client, "receiveResponseXML", ticket=ticket, response="",
                    hresult="0x80040400", message="QuickBooks found an error")) < 0
    assert "0x80040400" in call(client, "getLastError", ticket=ticket)


def test_failed_list_sync_does_not_advance_bookmark(client):
    run_session(client, full_responder)

    def broken(qbxml: str) -> str:
        if request_type(qbxml) == "CustomerQueryRq":
            return sim._wrap('<CustomerQueryRs requestID="1" statusCode="3170" '
                             'statusSeverity="Error" statusMessage="SIMULATED failure"/>')
        return full_responder(qbxml)

    pct, _ = run_session(client, broken)
    assert pct < 0
    assert counts(client)["customers"]["last_time_modified"] == "2026-11-23T08:00:00-05:00"


def test_connection_error_returns_done(client):
    ticket, _ = login(client)
    assert call(client, "connectionError", ticket=ticket, hresult="0x80040408",
                message="Could not start QuickBooks") == "done"


def test_unknown_ticket(client):
    assert send(client, "not-a-ticket") == ""
    assert "Unknown" in call(client, "getLastError", ticket="not-a-ticket")


def test_bad_soap_returns_fault(client):
    r = client.post("/qbwc", content=b"not xml")
    assert r.status_code == 500 and "Fault" in r.text
