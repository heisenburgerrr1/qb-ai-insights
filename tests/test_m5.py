"""Jobs, tax data, CSV exports and verified charts. QuickBooks responses are SIMULATED."""
from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai.base import ChatResult, ToolCallRecord
from app.ai.chat import ChatService
from app.ai.gemini import GeminiProvider
from app.ai.tools import TOOLS_BY_NAME, ToolError, run_tool
from app.main import create_app

from .test_qbwc_protocol import full_responder, make_settings, run_session

CF = r"C:\QB DATA\Sample.QBW"


@pytest.fixture()
def synced(tmp_path: Path):
    client = TestClient(create_app(make_settings(tmp_path)))
    run_session(client, full_responder)
    return client, client.app.state.db


def read_csv(resp) -> list[list[str]]:
    assert resp.status_code == 200, resp.text
    assert resp.content.startswith(b"\xef\xbb\xbf")  # BOM so Excel opens it cleanly
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig"))))


# ---- jobs and tax --------------------------------------------------------------------

def test_jobs_have_details_and_sales(synced):
    _, db = synced
    r = run_tool(db, "get_jobs", {})
    (job,) = r["rows"]
    assert job["job"].endswith(":Spring Camp")
    assert (job["status"], job["type"], job["start"], job["projected_end"]) == \
        ("InProgress", "Camps", "2026-03-01", "2026-06-30")
    assert job["sales_before_tax"] == "300.00"
    assert run_tool(db, "get_jobs", {"status": "Closed"})["rows"] == []


def test_tax_summary(synced):
    _, db = synced
    r = run_tool(db, "get_tax_summary", {})
    codes = {c["code"]: c for c in r["tax_codes"]}
    assert codes["H"]["sales_tax_item"] == "HST ON (13.0%, agency: Receiver General)"
    assert codes["E"]["taxable"] == "false"
    sales_h = next(x for x in r["rows"] if x["side"] == "sales" and x["tax_code"] == "H")
    assert sales_h["amount_before_tax"] == "2300.00"  # three invoices' lines coded H
    # tax on sales documents: 130 + 39 + 130 + 6.50 (receipt) - 13 (credit memo)
    assert r["sales_tax_on_sales_documents"][0]["tax_total"] == "292.50"


def test_existing_database_gets_job_and_tax_columns(tmp_path):
    from app.db import Database
    path = tmp_path / "old.db"
    db = Database(path)
    with db.connect() as conn:
        for col in ("job_start_date", "job_projected_end_date", "job_end_date", "job_description", "job_type"):
            conn.execute(f"ALTER TABLE customers DROP COLUMN {col}")
        conn.execute("INSERT INTO customers (company_file, list_id, raw_xml, synced_at) VALUES ('c', 'J1', "
                     "'<CustomerRet><ListID>J1</ListID><JobStartDate>2026-01-05</JobStartDate>"
                     "<JobTypeRef><FullName>Camps</FullName></JobTypeRef></CustomerRet>', 'now')")
    db2 = Database(path)
    with db2.connect() as conn:
        row = conn.execute("SELECT job_start_date, job_type FROM customers WHERE list_id='J1'").fetchone()
    assert (row[0], row[1]) == ("2026-01-05", "Camps")


# ---- exports ------------------------------------------------------------------------------

def test_csv_exports(synced):
    client, db = synced
    rows = read_csv(client.get("/export/transactions.csv?type=Invoice"))
    header, data = rows[0], rows[1:]
    assert "raw_xml" not in header and "txn_type" in header and len(data) == 3
    lines = read_csv(client.get("/export/transaction_lines.csv?from=2026-10-01&to=2026-10-31"))
    assert lines[0][:3] == ["txn_date", "ref_number", "transaction_name"]
    assert all(r[0].startswith("2026-10") for r in lines[1:])
    assert len(read_csv(client.get("/export/jobs.csv"))) == 2
    assert len(read_csv(client.get("/export/tax_codes.csv"))) == 3
    inv = read_csv(client.get("/export/report/inventory_valuation/as_of.csv"))
    assert inv[0][:4] == ["level", "kind", "line", "On Hand"]
    assert client.get("/export/transactions.csv?type=Payroll").status_code == 400
    assert client.get("/export/secrets.csv").status_code == 400
    assert client.get("/export/transactions.csv?from=2026/01/01").status_code == 400
    sets = {d["key"]: d for d in client.get("/api/status").json()["datasets"]}
    assert sets["vendors"]["dated"] is False and sets["transactions"]["dated"] is True


def test_export_link_lookup(synced):
    _, db = synced
    r = run_tool(db, "get_export_link", {"dataset": "transactions", "txn_type": "Bill",
                                         "from_date": "2026-10-01"})
    assert r["download_url"] == "/export/transactions.csv?from=2026-10-01&type=Bill"
    assert r["rows_in_file"] == 2
    rep = run_tool(db, "get_export_link", {"dataset": "quickbooks_report", "report": "inventory_valuation"})
    assert rep["download_url"] == "/export/report/inventory_valuation/as_of.csv"


# ---- charts -----------------------------------------------------------------------------------

class ChartProvider:
    """Stands in for Gemini: fetches the P&L, then charts it (optionally with a made-up value)."""
    name, model = "fake", "fake-1"

    def __init__(self, invent: bool):
        self.invent = invent

    def run(self, system, history, message, tools, execute):
        pl = execute("get_profit_and_loss", {"from_month": "2026-09", "to_month": "2026-10"})
        values = [float(m["income"]) for m in pl["rows"]]
        if self.invent:
            values[0] = 1234.56
        chart = execute("make_chart", {"chart_type": "bar", "title": "Income by month", "labels":
                                       [m["month"] for m in pl["rows"]], "values": values})
        return ChatResult("Here is the chart.", [ToolCallRecord("make_chart", {}, result=chart)], self.model)


def test_chart_uses_only_numbers_from_lookups(synced):
    client, db = synced
    ok = ChatService(client.app.state.settings, db, provider=ChartProvider(invent=False)).ask("chart income")
    spec = ok["tool_calls"][0]["result"]["chart"]
    assert spec["labels"] == ["2026-09", "2026-10"] and spec["series"][0]["values"] == [1000.0, 1300.0]
    with pytest.raises(ToolError) as e:
        ChatService(client.app.state.settings, db, provider=ChartProvider(invent=True)).ask("chart income")
    assert "1234.56" in str(e.value) and "not returned by any lookup" in str(e.value)


def test_chart_argument_validation(synced):
    _, db = synced
    with pytest.raises(ToolError):
        run_tool(db, "make_chart", {"chart_type": "pie", "title": "x", "labels": ["a"], "values": [1]})
    with pytest.raises(ToolError):
        run_tool(db, "make_chart", {"chart_type": "bar", "title": "x", "labels": ["a", "b"], "values": [1]})
    with pytest.raises(ToolError):
        run_tool(db, "make_chart", {"chart_type": "bar", "title": "x", "labels": ["a"], "values": ["1"]})


def test_gemini_gets_array_schemas():
    decl = GeminiProvider._declaration(TOOLS_BY_NAME["make_chart"])
    props = decl["parameters"]["properties"]
    assert props["labels"] == {**props["labels"], "type": "array", "items": {"type": "string"}}
    assert props["values"]["items"] == {"type": "number"}
