"""Milestone 4: items, QuickBooks' own report library, item-aware vendor expenses.
QuickBooks responses are SIMULATED."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai.tools import ToolError, run_tool
from app.main import create_app

from . import qbwc_sim as sim
from .test_qbwc_protocol import full_responder, make_settings, request_type, run_session

CF = r"C:\QB DATA\Sample.QBW"


@pytest.fixture()
def synced(tmp_path: Path):
    client = TestClient(create_app(make_settings(tmp_path)))
    run_session(client, full_responder)
    return client, client.app.state.db


def test_hockey_sticks_inventory_value_from_quickbooks_report(synced):
    """Regression: 'total hockey sticks asset value' was answered with 'no such item'
    because items and the Inventory Valuation report were not synced."""
    _, db = synced
    r = run_tool(db, "get_quickbooks_report",
                 {"report": "inventory_valuation", "section_contains": "hockey sticks"})
    assert r["period"].startswith("as of ")
    total = next(x for x in r["rows"] if x["line"] == "Total Hockey Sticks (Hockey Sticks)")
    assert total["Asset Value"] == "1711.80" and total["On Hand"] == "297"
    lines = [x["line"] for x in r["rows"]]
    assert lines[0] == "Hockey Sticks (Hockey Sticks)" and "Replica Mini Kitchener Blades" in lines
    assert "Mini Lord Stulney Cup (Silver Cup)" not in lines  # only the requested section
    assert r["columns"][:3] == ["On Hand", "Avg Cost", "Asset Value"]


def test_items_are_synced_and_searchable(synced):
    _, db = synced
    r = run_tool(db, "search_items", {"name_contains": "hockey stick"})
    rows = {x["item"]: x for x in r["rows"]}
    blades = rows["Hockey Sticks:Replica Mini Kitchener Blades"]
    assert (blades["type"], blades["on_hand"], blades["asset_value_qty_x_avg_cost"]) == ("Inventory", "140", "756.00")
    svc = run_tool(db, "search_items", {"name_contains": "skate"})["rows"][0]
    assert (svc["type"], svc["sales_price"], svc["income_account"]) == ("Service", "10.00", "Program Fees")
    with pytest.raises(ToolError) as e:
        run_tool(db, "search_items", {"name_contains": "Zamboni"})
    assert "Nothing was totalled" in str(e.value)


def test_report_periods(synced):
    _, db = synced
    r = run_tool(db, "get_quickbooks_report", {"report": "sales_by_item"})
    assert r["period"].endswith("(all time)")
    assert {"all", "2025", "2026"} <= set(r["available_periods"])
    assert run_tool(db, "get_quickbooks_report", {"report": "sales_by_item", "period": "2026"})["rows"]
    with pytest.raises(ToolError):
        run_tool(db, "get_quickbooks_report", {"report": "sales_by_item", "period": "1999"})
    with pytest.raises(ToolError):
        run_tool(db, "get_quickbooks_report", {"report": "payroll_summary"})


def test_one_rejected_report_does_not_stop_the_others(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))

    def trial_balance_fails(qbxml):
        if "TrialBalance" in qbxml:
            return sim._wrap('<GeneralSummaryReportQueryRs requestID="1" statusCode="3140" '
                             'statusSeverity="Error" statusMessage="SIMULATED: report not available"/>')
        return full_responder(qbxml)

    pct, closing = run_session(client, trial_balance_fails)
    assert pct == 100 and "Problems" in closing
    db = client.app.state.db
    keys = {x["report_key"] for x in db.report_index(CF)}
    assert "trial_balance" not in keys
    assert {"inventory_valuation", "sales_by_item", "purchases_by_vendor"} <= keys  # later ones still ran
    assert any("TrialBalance (all)" in p["task"]
               for p in client.get("/api/status").json()["latest_run_problems"])


def test_item_lines_are_classified_for_vendor_expenses(synced):
    """Purchases recorded with items: a non-inventory item posting to an expense account
    counts as an expense; an inventory item (asset) does not."""
    _, db = synced
    db.upsert_transactions(CF, "Bill", [(
        {"txn_id": "T-B9", "txn_date": "2026-10-20", "ref_number": "IT-1", "entity_name": "Rink Co",
         "total_amount": "330.00"},
        [{"line_kind": "item", "item_name": "Ice Time Block", "amount": "300.00"},
         {"line_kind": "item", "item_name": "Hockey Sticks:Replica Mini Kitchener Blades", "amount": "20.00"},
         {"line_kind": "item", "item_name": "Unknown Thing", "amount": "10.00"}])])
    r = run_tool(db, "get_expenses_by_vendor", {"vendor_contains": "Rink Co"})
    row = r["rows"][0]
    assert row["expenses_excl_tax"] == "300.00"                  # Ice Time Block -> Ice Rental (Expense)
    assert row["item_purchases_not_classified"] == "10.00"      # unknown item reported, not guessed
    assert row["other_amounts_paid"] == "20.00"                 # inventory purchase: an asset


def test_coverage_lists_reports_and_items(synced):
    _, db = synced
    cov = run_tool(db, "get_data_coverage", {})
    assert cov["items_stored"] == 5
    assert "inventory_valuation (as_of)" in cov["quickbooks_reports_stored"]


def test_prompt_forbids_claiming_things_do_not_exist(synced):
    client, db = synced
    from app.ai.chat import ChatService
    prompt = ChatService(client.app.state.settings, db)._system_prompt()
    assert "never claim it does not exist" in prompt


def test_inventory_valuation_request_has_no_summarize_columns(tmp_path):
    """Regression: QuickBooks rejected InventoryValuationSummary with statusCode 3151
    'Cannot use the element SummarizeColumnsBy in this request'."""
    client = TestClient(create_app(make_settings(tmp_path)))
    sent = []
    pct, closing = run_session(client, full_responder, sent)
    inv = [r for r in sent if "InventoryValuationSummary" in r]
    assert len(inv) == 1 and "SummarizeColumnsBy" not in inv[0]
    assert pct == 100 and "Problems" not in closing
    assert client.get("/api/status").json()["recent_runs"][0]["status"] == "success"


def test_any_report_rejecting_summarize_columns_is_retried_without_it(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    sent = []

    def picky(qbxml):
        if "SalesByCustomerSummary" in qbxml and "SummarizeColumnsBy" in qbxml:
            return sim._reject_summarize()
        return full_responder(qbxml)

    pct, closing = run_session(client, picky, sent)
    assert pct == 100 and "Problems" not in closing
    tries = [r for r in sent if "SalesByCustomerSummary" in r]
    assert "SummarizeColumnsBy" in tries[0] and all("SummarizeColumnsBy" not in r for r in tries[1:])
    keys = {(x["report_key"], x["period"]) for x in client.app.state.db.report_index(CF)}
    assert ("sales_by_customer", "all") in keys and ("sales_by_customer", "2026") in keys


def test_sales_rep_question(synced):
    """Regression: 'Kyle Kilat's all-time sales' failed because sales reps were not synced;
    the chat searched customers/vendors only."""
    _, db = synced
    found = run_tool(db, "find_names", {"name": "kyle kilat"})
    assert {"kind": "sales rep", "name": "Kyle Kilat (initials KK)"} in found["rows"]
    r = run_tool(db, "get_sales_by_rep", {"rep_contains": "Kyle Kilat"})
    (row,) = r["rows"]
    assert row["sales_rep"] == "Kyle Kilat (KK)" and row["sales_before_tax"] == "2000.00"
    assert (row["quickbooks_report"], row["matches_quickbooks"]) == ("2000.00", True)
    txns = run_tool(db, "search_transactions", {"sales_rep_contains": "KK"})
    assert {t["ref"] for t in txns["rows"]} == {"1001", "1003"}
    with pytest.raises(ToolError) as e:
        run_tool(db, "get_sales_by_rep", {"rep_contains": "Kylie Kilatt-Zed"})
    assert "Nothing was totalled" in str(e.value)


def test_find_names_unknown_gives_only_real_suggestions(synced):
    _, db = synced
    with pytest.raises(ToolError) as e:
        run_tool(db, "find_names", {"name": "Kyle & Co"})
    msg = str(e.value)
    assert "Nothing was totalled" in msg
    if "Closest names:" in msg:  # any suggestion must be a real stored name
        suggested = msg.split("Closest names:")[1].split(".")[0]
        assert "Kyle & Co" not in suggested


def test_existing_database_gets_sales_rep_backfilled(tmp_path):
    """Upgrading: transactions synced before this version get their rep from stored XML."""
    import sqlite3
    from app.db import Database
    path = tmp_path / "old.db"
    db = Database(path)
    with db.connect() as conn:  # simulate an old database without the column
        conn.execute("ALTER TABLE transactions RENAME TO t_old")
        conn.execute("CREATE TABLE transactions AS SELECT * FROM t_old WHERE 0")
        conn.execute("ALTER TABLE transactions DROP COLUMN sales_rep")
        conn.execute("DROP TABLE t_old")
        conn.execute("INSERT INTO transactions (company_file, txn_type, txn_id, raw_xml, synced_at) VALUES "
                     "('c', 'Invoice', 'X1', '<InvoiceRet><SalesRepRef><ListID>1</ListID>"
                     "<FullName>KK</FullName></SalesRepRef></InvoiceRet>', 'now')")
    Database(path)  # reopening runs the migration
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT sales_rep FROM transactions WHERE txn_id='X1'").fetchone()[0] == "KK"


def test_prompt_forbids_thinking_out_loud(synced):
    client, db = synced
    from app.ai.chat import ChatService
    prompt = ChatService(client.app.state.settings, db)._system_prompt()
    assert "Never write out plans" in prompt and "find_names" in prompt
