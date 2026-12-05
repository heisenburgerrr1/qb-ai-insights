"""v0.9: Claude as a provider, and complete data for large company files
(every transaction type, the General Ledger month by month, aging reports,
lookups whose totals cover every match). QuickBooks and Anthropic are simulated."""
from __future__ import annotations

import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import setup_core
from app.ai.base import AIError, HistoryTurn
from app.ai.claude import ClaudeProvider, list_models
from app.ai.claude import test_model as claude_test_model
from app.ai.tools import TOOLS, ToolError, run_tool
from app.config import load_settings
from app.main import create_app

from . import qbwc_sim as sim
from .test_qbwc_protocol import full_responder, make_settings, request_type, run_session

CF = r"C:\QB DATA\Sample.QBW"
CLAUDE_KEY = "sk-ant-api03-TESTKEY-abcdefghijklmnop-wxyz"


# ---- Claude provider ---------------------------------------------------------------------

def claude_transport(log: list, script: list):
    """Fake Anthropic API: answers /v1/messages from `script` in order."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == CLAUDE_KEY
        assert request.headers["anthropic-version"] == "2023-06-01"
        body = json.loads(request.content) if request.content else None
        log.append((request.url.path, body))
        status, payload = script.pop(0)
        return httpx.Response(status, json=payload)
    return httpx.MockTransport(handler)


def test_claude_runs_lookups_and_answers():
    calls = []
    script = [
        (200, {"stop_reason": "tool_use", "usage": {"input_tokens": 10, "output_tokens": 5}, "content": [
            {"type": "text", "text": "Let me check."},
            {"type": "tool_use", "id": "toolu_1", "name": "get_vendor_balances", "input": {}}]}),
        (200, {"stop_reason": "end_turn", "usage": {"input_tokens": 20, "output_tokens": 8},
               "content": [{"type": "text", "text": "You owe 800.00."}]}),
    ]
    p = ClaudeProvider(CLAUDE_KEY, "claude-sonnet-5-5", transport=claude_transport(calls, script))
    seen = []
    result = p.run("system text", [HistoryTurn("assistant", "Hi"), HistoryTurn("user", "earlier q"),
                                   HistoryTurn("assistant", "earlier a")], "How much do we owe?", TOOLS,
                   lambda name, args: seen.append(name) or {"owed_total": "800.00"})
    assert result.answer == "You owe 800.00." and result.model == "claude-sonnet-5-5"
    assert seen == ["get_vendor_balances"] and result.total_tokens == 43
    first = calls[0][1]
    assert calls[0][0] == "/v1/messages" and first["model"] == "claude-sonnet-5-5" and first["system"] == "system text"
    assert [m["role"] for m in first["messages"]] == ["user", "assistant", "user", "assistant", "user"]
    tool = next(t for t in first["tools"] if t["name"] == "query_ledger")
    assert tool["input_schema"]["properties"]["group_by"]["enum"][0] == "none"
    second = calls[1][1]["messages"]
    assert second[-2]["role"] == "assistant" and second[-2]["content"][1]["id"] == "toolu_1"  # sent back unchanged
    res = second[-1]["content"][0]
    assert res["type"] == "tool_result" and res["tool_use_id"] == "toolu_1" and json.loads(res["content"]) == {"owed_total": "800.00"}


def test_claude_tool_errors_are_reported_back_to_the_model():
    calls = []
    script = [(200, {"stop_reason": "tool_use", "content": [
                   {"type": "tool_use", "id": "t1", "name": "get_profit_and_loss", "input": {"from_month": "bad"}}]}),
              (200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Fixed."}]})]
    p = ClaudeProvider(CLAUDE_KEY, "claude-haiku-5-5", transport=claude_transport(calls, script))

    def execute(name, args):
        raise ToolError("from_month must be a month like 2026-03")
    r = p.run("s", [], "q", TOOLS, execute)
    sent = calls[1][1]["messages"][-1]["content"][0]
    assert sent["is_error"] is True and "2026-03" in sent["content"] and r.tool_calls[0].error


def test_claude_busy_falls_back_and_explains():
    calls = []
    script = [(529, {"error": {"message": "Overloaded"}}),
              (200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "OK"}]})]
    p = ClaudeProvider(CLAUDE_KEY, "claude-opus-5-5", fallback_models=["claude-haiku-5-5"],
                       transport=claude_transport(calls, script))
    assert p.run("s", [], "q", TOOLS, lambda n, a: {}).model == "claude-haiku-5-5"
    p2 = ClaudeProvider(CLAUDE_KEY, "claude-opus-5-5",
                        transport=claude_transport([], [(529, {"error": {"message": "Overloaded"}})]))
    with pytest.raises(AIError) as e:
        p2.run("s", [], "q", TOOLS, lambda n, a: {})
    assert "busy" in str(e.value) and "backup models" in str(e.value)
    p3 = ClaudeProvider(CLAUDE_KEY, "claude-x", transport=claude_transport([], [(404, {"error": {"message": "nope"}})]))
    with pytest.raises(AIError) as e:
        p3.run("s", [], "q", TOOLS, lambda n, a: {})
    assert "pick a model" in str(e.value)
    with pytest.raises(AIError):
        ClaudeProvider("", "claude-x")


def test_claude_model_list_and_test():
    calls = []
    script = [(200, {"data": [{"id": "claude-opus-5-5", "lifecycle": "active"},
                              {"id": "claude-old-1", "lifecycle": "retired"}], "has_more": True, "last_id": "claude-old-1"}),
              (200, {"data": [{"id": "claude-haiku-5-5"}], "has_more": False}),
              (200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "OK"}]}),
              (529, {"error": {"message": "Overloaded"}})]
    t = claude_transport(calls, script)
    assert list_models(CLAUDE_KEY, transport=t) == ["claude-opus-5-5", "claude-haiku-5-5"]
    assert claude_test_model(CLAUDE_KEY, "claude-haiku-5-5", transport=t)["ok"] is True
    busy = claude_test_model(CLAUDE_KEY, "claude-opus-5-5", transport=t)
    assert busy["ok"] is False and "Busy" in busy["message"]


def fake_both():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.anthropic.com":
            if request.headers.get("x-api-key") != CLAUDE_KEY:
                return httpx.Response(401, json={"error": {"message": "invalid x-api-key"}})
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5-5"}, {"id": "claude-haiku-5-5"}],
                                                 "has_more": False})
            return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "OK"}]})
        return httpx.Response(200, json={"models": [{"name": "models/gemini-3.5-flash-lite",
                                                     "supportedGenerationMethods": ["generateContent"]}]})
    return httpx.MockTransport(handler)


def test_switching_provider_keeps_each_key(tmp_path):
    env = tmp_path / ".env"
    setup_core.ensure_env(env)
    client = TestClient(create_app(load_settings(env), env_file=env))
    client.app.state.ai_transport = fake_both()
    client.post("/api/settings/ai", json={"provider": "gemini", "api_key": "AIzaGEMINIKEY12345678",
                                          "model": "gemini-3.5-flash-lite"})
    bad = client.post("/api/settings/ai/models", json={"provider": "claude", "api_key": "wrongkey12345"})
    assert bad.status_code == 400 and "Anthropic did not accept" in bad.json()["error"]
    assert client.post("/api/settings/ai/models", json={"provider": "claude"}).json()["error"] == "Paste your API key first."
    models = client.post("/api/settings/ai/models", json={"provider": "claude", "api_key": CLAUDE_KEY}).json()
    assert models == {"provider": "claude", "models": ["claude-sonnet-5-5", "claude-haiku-5-5"]}
    assert client.post("/api/settings/ai/test", json={"provider": "claude", "api_key": CLAUDE_KEY,
                                                      "model": "claude-haiku-5-5"}).json()["ok"]
    r = client.post("/api/settings/ai", json={"provider": "claude", "api_key": CLAUDE_KEY, "model": "claude-sonnet-5-5",
                                              "fallbacks": ["claude-haiku-5-5"]}).json()["settings"]["ai"]
    assert r["provider"] == "claude" and r["model"] == "claude-sonnet-5-5" and r["key_hint"] == "…wxyz"
    by = {p["id"]: p for p in r["providers"]}
    assert by["gemini"]["key_set"] and by["gemini"]["model"] == "gemini-3.5-flash-lite"  # kept
    saved = setup_core.read_env(env)
    assert saved["AI_PROVIDER"] == "claude" and saved["ANTHROPIC_API_KEY"] == CLAUDE_KEY
    assert saved["GEMINI_API_KEY"] == "AIzaGEMINIKEY12345678"
    assert CLAUDE_KEY not in client.get("/api/settings").text and CLAUDE_KEY not in client.get("/api/status").text
    provider = client.app.state.chat._get_provider()
    assert provider.name == "claude" and provider.fallback_models == ["claude-haiku-5-5"]
    assert client.get("/api/status").json()["ai"] == {"configured": True, "provider": "claude",
                                                      "model": "claude-sonnet-5-5", "message": ""}
    # removing the Claude key leaves Gemini's
    client.post("/api/settings/ai/remove-key", json={"provider": "claude"})
    saved = setup_core.read_env(env)
    assert saved["ANTHROPIC_API_KEY"] == "" and saved["GEMINI_API_KEY"] == "AIzaGEMINIKEY12345678"


# ---- complete data ---------------------------------------------------------------------------

@pytest.fixture()
def synced(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    sent: list[str] = []
    pct, closing = run_session(client, full_responder, sent)
    assert pct == 100, closing
    return client, client.app.state.db, sent


def test_more_types_lists_and_ledger_are_synced(synced):
    client, db, sent = synced
    rqs = {request_type(r) for r in sent}
    assert {"DepositQueryRq", "TransferQueryRq", "EstimateQueryRq", "EmployeeQueryRq", "ClassQueryRq",
            "GeneralDetailReportQueryRq", "AgingReportQueryRq"} <= rqs
    deposit = [r for r in sent if request_type(r) == "DepositQueryRq"][0]
    assert "IncludeLineItems" not in deposit and 'iterator="Start"' in deposit
    estimate = [r for r in sent if request_type(r) == "EstimateQueryRq"][0]
    assert "<IncludeLineItems>true</IncludeLineItems>" in estimate
    # every month of every active year, one request each, with the chosen columns
    ledger_rq = [r for r in sent if request_type(r) == "GeneralDetailReportQueryRq"]
    months = sorted(re.search(r"<FromReportDate>([\d-]+)<", r).group(1)[:7] for r in ledger_rq)
    assert months[0] == "2025-01" and "2025-03" in months and "2026-10" in months and len(months) == len(set(months))
    assert "<IncludeColumn>SplitAccount</IncludeColumn>" in ledger_rq[0]
    summary = db.ledger_summary(CF)
    assert summary["lines"] == 9 and summary["months"] == len(months)
    st = client.get("/api/status").json()
    assert st["ledger"]["lines"] == 9 and not st["latest_run_problems"]
    names = {r["kind"]: r["name"] for r in run_tool(db, "find_names", {"name": "dana"})["rows"]}
    assert names == {"employee, class or other name": "Dana Coach (employee)", "name in the General Ledger": "Dana Coach"}
    dep = run_tool(db, "search_transactions", {"txn_type": "Deposit"})
    assert dep["totals_by_type"][0]["total"] == "1500.00"


def test_query_ledger_totals_cover_every_line(synced):
    _, db, _ = synced
    pay = run_tool(db, "query_ledger", {"account_contains": "payroll", "group_by": "name", "limit": 1})
    assert pay["matching_lines"] == 2 and pay["totals_all_matches"]["net_debit_minus_credit"] == "750.00"
    assert pay["groups"] == [{"group": "Dana Coach", "lines": 2, "debits": "750.00", "credits": "0.00",
                              "net_debit_minus_credit": "750.00"}]
    assert len(pay["rows"]) == 1 and pay["next_offset"] == 1  # one row listed, but totals cover both
    page2 = run_tool(db, "query_ledger", {"account_contains": "payroll", "group_by": "none", "limit": 1, "offset": 1})
    assert page2["rows"][0]["date"] == "2025-03-14" and page2["next_offset"] is None
    by_month = run_tool(db, "query_ledger", {"txn_type_contains": "paycheque", "account_contains": "payroll",
                                             "group_by": "month"})
    assert [g["group"] for g in by_month["groups"]] == ["2025-03", "2026-10"]
    income = run_tool(db, "query_ledger", {"account_contains": "program fees", "from_date": "2026-01-01",
                                           "to_date": "2026-12-31", "group_by": "account"})
    assert income["totals_all_matches"]["net_debit_minus_credit"] == "-2300.00"  # income is a credit
    with pytest.raises(ToolError) as e:
        run_tool(db, "query_ledger", {"name_contains": "dana koach"})
    assert "Dana Coach" in str(e.value)  # suggests the close name
    with pytest.raises(ToolError):
        run_tool(db, "query_ledger", {"group_by": "everything"})


def test_ledger_later_syncs_read_only_what_changed(synced, tmp_path):
    client, db, first = synced
    n_first = sum(request_type(r) == "GeneralDetailReportQueryRq" for r in first)
    sent: list[str] = []
    run_session(client, full_responder, sent)
    again = [re.search(r"<FromReportDate>([\d-]+)<", r).group(1)[:7] for r in sent
             if request_type(r) == "GeneralDetailReportQueryRq"]
    # the simulator returns the same records again, so their months count as changed,
    # plus the newest months; far fewer than the first full read
    assert 0 < len(again) < n_first
    assert {"2026-10", "2026-11"} <= set(again)  # the newest months are always re-read
    assert "2025-01" not in again                 # an unchanged old month is not
    assert db.ledger_summary(CF)["lines"] == 9  # replaced, never duplicated
    client.post("/api/sync/full-next", headers={"Accept": "application/json"})
    sent3: list[str] = []
    run_session(client, full_responder, sent3)
    assert sum(request_type(r) == "GeneralDetailReportQueryRq" for r in sent3) == n_first


def test_ledger_falls_back_to_default_columns(tmp_path):
    def responder(qbxml):
        if request_type(qbxml) == "GeneralDetailReportQueryRq" and "IncludeColumn" in qbxml:
            return sim._wrap('<GeneralDetailReportQueryRs requestID="1" statusCode="3120" statusSeverity="Error" '
                             'statusMessage="SIMULATED: IncludeColumn value not supported"/>')
        if request_type(qbxml) == "GeneralDetailReportQueryRq":
            start = re.search(r"<FromReportDate>([\d-]+)<", qbxml).group(1)
            return sim.sim_ledger(start, with_types=False)  # titles only (Type, Date, Num, ...)
        return full_responder(qbxml)
    client = TestClient(create_app(make_settings(tmp_path)))
    pct, closing = run_session(client, responder)
    db = client.app.state.db
    assert pct == 100 and "General Ledger" not in closing
    pay = run_tool(db, "query_ledger", {"name_contains": "dana", "account_contains": "payroll"})
    assert pay["totals_all_matches"]["net_debit_minus_credit"] == "750.00"
    assert pay["rows"][0]["split"] == "Chequing"


def test_ledger_stops_after_repeated_failures(tmp_path):
    def responder(qbxml):
        if request_type(qbxml) == "GeneralDetailReportQueryRq":
            return sim._wrap('<GeneralDetailReportQueryRs requestID="1" statusCode="3200" statusSeverity="Error" '
                             'statusMessage="SIMULATED: report failed"/>')
        return full_responder(qbxml)
    client = TestClient(create_app(make_settings(tmp_path)))
    sent: list[str] = []
    pct, closing = run_session(client, responder, sent)
    assert pct == 100 and "General Ledger" in closing
    assert sum(request_type(r) == "GeneralDetailReportQueryRq" for r in sent) == 4  # 1 retry + 3 failures
    with pytest.raises(ToolError) as e:
        run_tool(client.app.state.db, "query_ledger", {})
    assert "not been read yet" in str(e.value)


def test_aging_reports(synced):
    _, db, sent = synced
    ar = [r for r in sent if "ARAgingSummary" in r][0]
    assert "<ToReportDate>" in ar and "SummarizeColumnsBy" not in ar
    r = run_tool(db, "get_quickbooks_report", {"report": "ar_aging", "period": "as_of"})
    text = json.dumps(r)
    assert "Maple Leafs Minor" in text and "1 - 30" in text and "250.00" in text
    assert "800.00" in json.dumps(run_tool(db, "get_quickbooks_report", {"report": "ap_aging", "period": "as_of"}))


def test_search_totals_cover_every_match_and_page(synced):
    _, db, _ = synced
    r = run_tool(db, "search_transactions", {"txn_type": "Bill", "limit": 1})
    assert r["matches"] == 3 and len(r["rows"]) == 1 and r["next_offset"] == 1
    t = r["totals_by_type"][0]
    assert t["type"] == "Bill" and t["count"] == 3 and t["posted_to_books"] is True
    total_listed = sum(float(x["total"]) for x in run_tool(db, "search_transactions", {"txn_type": "Bill", "limit": 50})["rows"])
    assert float(t["total"]) == pytest.approx(total_listed)
    p2 = run_tool(db, "search_transactions", {"txn_type": "Bill", "limit": 2, "offset": 2})
    assert len(p2["rows"]) == 1 and p2["next_offset"] is None


def test_general_ledger_export(synced):
    client, _, _ = synced
    r = client.get("/export/general_ledger.csv", params={"from": "2026-10-01", "to": "2026-10-31"})
    assert r.status_code == 200
    text = r.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0].startswith("period_start,line_no,txn_type,txn_date") and len(lines) == 1 + 5
    assert "Paycheque" in text and "Dana Coach" in text
    sets = {d["key"]: d for d in client.get("/api/status").json()["datasets"]}
    assert sets["general_ledger"]["dated"] and not sets["general_ledger"]["typed"] and sets["transactions"]["typed"]


# ---- requests the edition doesn't support (as seen on Enterprise 2024 Canada) -------------

def canada_responder(qbxml: str) -> str:
    rq = request_type(qbxml)
    if rq == "SalesTaxPaymentCheckQueryRq":
        return sim._wrap('<SalesTaxPaymentCheckQueryRs requestID="1" statusCode="1030" statusSeverity="Error" '
                         'statusMessage="This request is not supported by this implementation."/>')
    if rq == "GeneralSummaryReportQueryRq" and "InventoryStockStatusByItem" in qbxml:
        return sim._wrap('<GeneralSummaryReportQueryRs requestID="1" statusCode="510" statusSeverity="Warn" '
                         'statusMessage="Unable to return object."/>')
    return full_responder(qbxml)


def test_unsupported_requests_are_remembered_not_reported(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    sent: list[str] = []
    pct, closing = run_session(client, canada_responder, sent)
    st = client.get("/api/status").json()
    assert pct == 100 and "Problems" not in closing
    assert st["recent_runs"][0]["status"] == "success" and st["latest_run_problems"] == []
    assert st["not_available"] == ["report:InventoryStockStatusByItem", "txn:SalesTaxPaymentCheck"]
    stock = [r for r in sent if "InventoryStockStatusByItem" in r][0]
    a, b = re.search(r"<FromReportDate>([\d-]+)</FromReportDate><ToReportDate>([\d-]+)<", stock).groups()
    assert a < b  # asked for a period, not a single day
    # the next sync doesn't ask again, also not in the deleted-transactions check
    sent2: list[str] = []
    assert run_session(client, canada_responder, sent2)[0] == 100
    assert not any("SalesTaxPaymentCheck" in r or "InventoryStockStatusByItem" in r for r in sent2)
    assert any(request_type(r) == "DepositQueryRq" for r in sent2)
    # "Re-read everything" tries them once more (e.g. after a QuickBooks upgrade)
    client.post("/api/sync/full-next", headers={"Accept": "application/json"})
    sent3: list[str] = []
    run_session(client, canada_responder, sent3)
    assert any(request_type(r) == "SalesTaxPaymentCheckQueryRq" for r in sent3)


def test_deletion_types_unknown_at_this_version_are_dropped(tmp_path):
    def responder(qbxml):
        if request_type(qbxml) == "TxnDeletedQueryRq":
            for bad in ("Transfer", "ARRefundCreditCard"):  # QuickBooks names one at a time
                if f"<TxnDelType>{bad}</TxnDelType>" in qbxml:
                    return sim._wrap(
                        '<TxnDeletedQueryRs requestID="1" statusCode="3110" statusSeverity="Error" '
                        f'statusMessage="The enumerated value &quot;{bad}&quot; in the field &quot;TxnDelType&quot; '
                        'is unknown or invalid for the qbXML version in use."/>')
        return full_responder(qbxml)
    client = TestClient(create_app(make_settings(tmp_path)))
    run_session(client, responder)                       # first sync: full, no deletion check
    sent: list[str] = []
    pct, closing = run_session(client, responder, sent)  # incremental: deletion checks run
    st = client.get("/api/status").json()
    assert pct == 100 and "Problems" not in closing and st["recent_runs"][0]["status"] == "success"
    checks = [r for r in sent if request_type(r) == "TxnDeletedQueryRq"]
    assert len(checks) == 4  # original types + 3 tries for the newer ones
    assert "Transfer" not in checks[-1] and "ARRefundCreditCard" not in checks[-1] and "Deposit" in checks[-1]
    assert {"deltype:Transfer", "deltype:ARRefundCreditCard"} <= set(st["not_available"])
    assert client.app.state.db.txn_counts(CF)  # transfers etc. are still synced as records
    sent2: list[str] = []
    run_session(client, responder, sent2)                # next time: straight to the good list
    assert len([r for r in sent2 if request_type(r) == "TxnDeletedQueryRq"]) == 2


def test_name_lists_show_their_sync_time(synced):
    _, db, _ = synced
    row = next(r for r in db.list_counts(CF) if r["entity"] == "other_lists")
    assert row["records"] == 3 and row["last_synced_at"] and row["last_mode"] == "full" and row["records_last_run"] == 3
