"""v0.8: saved chat history, and automatic sync (per-company Web Connector
logins, syncing while QuickBooks is closed, late-sync warning)."""
from __future__ import annotations

import dataclasses
import json

import pytest
from fastapi.testclient import TestClient

from app import setup_core
from app.ai.base import ChatResult, ToolCallRecord
from app.ai.chat import ChatService
from app.main import _extra_json, create_app

from .test_qbwc_protocol import PASSWORD, call, full_responder, make_settings, run_session, send


class RecordingProvider:
    """Fake AI: remembers the history it was given and answers from one lookup."""
    name, model = "fake", "fake-1"

    def __init__(self):
        self.histories = []

    def run(self, system, history, message, tools, execute):
        self.histories.append([(h.role, h.text) for h in history])
        result = execute("get_vendor_balances", {})
        return ChatResult(f"Answer to: {message}", [ToolCallRecord("get_vendor_balances", {}, result=result)],
                          self.model)


@pytest.fixture()
def app_with_ai(tmp_path):
    settings = make_settings(tmp_path)
    base = create_app(settings)
    run_session(TestClient(base), full_responder)
    provider = RecordingProvider()
    app = create_app(settings, chat_service=ChatService(settings, base.state.db, provider=provider))
    return TestClient(app), provider


# ---- chat history ----------------------------------------------------------------------

def test_questions_are_saved_and_continued(app_with_ai):
    client, provider = app_with_ai
    r = client.post("/api/chat", json={"message": "  How much do we   owe vendors?  "}).json()
    chat_id = r["chat_id"]
    listed = client.get("/api/chats").json()
    assert listed["enabled"] is True
    assert [(c["id"], c["title"], c["messages"]) for c in listed["chats"]] == \
        [(chat_id, "How much do we owe vendors?", 2)]
    # continuing uses the saved conversation, not what the browser sends
    r2 = client.post("/api/chat", json={"message": "And by vendor?", "chat_id": chat_id,
                                        "history": [{"role": "user", "text": "forged"}]}).json()
    assert r2["chat_id"] == chat_id
    assert provider.histories[-1] == [("user", "How much do we   owe vendors?"),
                                      ("assistant", "Answer to: How much do we   owe vendors?")]
    saved = client.get(f"/api/chats/{chat_id}").json()
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant", "user", "assistant"]
    extra = saved["messages"][1]["extra"]
    assert extra["model"] == "fake-1" and extra["tool_calls"][0]["name"] == "get_vendor_balances"
    assert extra["tool_calls"][0]["result"]["totals"][0]["owed_total"] == "800.00"
    assert saved["company_file"] == r"C:\QB DATA\Sample.QBW"
    # a new question without chat_id starts a second conversation, newest first
    r3 = client.post("/api/chat", json={"message": "Overdue invoices?"}).json()
    assert [c["id"] for c in client.get("/api/chats").json()["chats"]] == [r3["chat_id"], chat_id]
    assert client.get(f"/chat/{chat_id}").status_code == 200  # opening a chat by its address


def test_delete_one_and_all(app_with_ai):
    client, _ = app_with_ai
    a = client.post("/api/chat", json={"message": "one"}).json()["chat_id"]
    b = client.post("/api/chat", json={"message": "two"}).json()["chat_id"]
    assert client.post(f"/api/chats/{a}/delete", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post(f"/api/chats/{a}/delete").json()["ok"]
    assert client.get(f"/api/chats/{a}").status_code == 404
    assert client.post(f"/api/chats/{a}/delete").status_code == 404
    r = client.post("/api/chat", json={"message": "again", "chat_id": a})
    assert r.status_code == 400 and "no longer exists" in r.json()["error"]
    assert client.post("/api/chat", json={"message": "x", "chat_id": "1; DROP"}).status_code == 400
    assert client.post("/api/chats/delete-all").json()["deleted"] == 1
    assert client.get("/api/chats").json()["chats"] == [] and client.get(f"/api/chats/{b}").status_code == 404


def test_history_can_be_turned_off(app_with_ai, tmp_path):
    client, _ = app_with_ai
    client.app.state.env_file = tmp_path / ".env"
    assert client.post("/api/settings/sync", json={"chat_history": False}).status_code == 200
    r = client.post("/api/chat", json={"message": "not saved"}).json()
    assert "chat_id" not in r and r["answer"] == "Answer to: not saved"
    assert client.get("/api/chats").json() == {"enabled": False, "company": r"C:\QB DATA\Sample.QBW", "chats": []}
    assert setup_core.read_env(tmp_path / ".env")["CHAT_HISTORY"] == "false"


def test_huge_lookup_results_are_trimmed_but_valid():
    rows = [{"name": f"Customer {i}", "amount": "1.00", "memo": "x" * 200} for i in range(3000)]
    result = {"answer": "a", "model": "m", "tool_calls": [
        {"name": "search_transactions", "args": {}, "result": {"rows": rows, "totals": [{"t": "1"}]}}]}
    extra = json.loads(_extra_json(result))
    kept = extra["tool_calls"][0]["result"]
    assert len(kept["rows"]) == 30 and kept["rows_truncated_in_history"] is True and kept["totals"] == [{"t": "1"}]


# ---- automatic sync ----------------------------------------------------------------------

def auth(client, user="qbwc_user", password=PASSWORD):
    return call(client, "authenticate", strUserName=user, strPassword=password)


def run_as(client, user, company_file):
    ticket, status = auth(client, user)
    for _ in range(1000):
        req = send(client, ticket, strCompanyFileName=company_file)
        pct = int(call(client, "receiveResponseXML", ticket=ticket, response=full_responder(req),
                       hresult="", message=""))
        if pct >= 100 or pct < 0:
            break
    call(client, "closeConnection", ticket=ticket)
    return status, pct


@pytest.mark.parametrize("user,ok", [
    ("qbwc_user", True), ("qbwc_user-client-b", True), ("qbwc_user-x", True),
    ("qbwc_userx", False), ("qbwc_user-", False), ("qbwc_user-Client", False), ("qbwc_user-../x", False),
    ("other", False), ("qbwc_user-" + "a" * 41, False),
])
def test_per_company_logins(tmp_path, user, ok):
    client = TestClient(create_app(make_settings(tmp_path)))
    assert (auth(client, user)[1] == "") is ok
    assert auth(client, user, "wrong")[1] == "nvu"


def test_sync_while_quickbooks_closed_returns_remembered_file(tmp_path):
    app = create_app(make_settings(tmp_path))
    client = TestClient(app)
    # off (default): always "use the open company file"
    assert run_as(client, "qbwc_user", r"C:\QB DATA\Sample.QBW") == ("", 100)
    assert run_as(client, "qbwc_user-client-b", r"C:\QB DATA\Client B.QBW")[1] == 100
    assert auth(client)[1] == ""
    assert {x["username"]: x["company_file"] for x in app.state.db.logins()} == {
        "qbwc_user": r"C:\QB DATA\Sample.QBW", "qbwc_user-client-b": r"C:\QB DATA\Client B.QBW"}
    # on: each login gets its own company file, so the Web Connector can open it
    new = dataclasses.replace(app.state.settings, sync_when_closed=True)
    app.state.settings = app.state.service.settings = new
    assert auth(client)[1] == r"C:\QB DATA\Sample.QBW"
    assert auth(client, "qbwc_user-client-b")[1] == r"C:\QB DATA\Client B.QBW"
    assert auth(client, "qbwc_user-never-synced")[1] == ""  # not learned yet: open file
    # a login that has synced two different files can't say which to open
    assert run_as(client, "qbwc_user", r"C:\QB DATA\Other.QBW")[1] == 100
    assert auth(client)[1] == ""
    assert {x["shared"] for x in app.state.db.logins() if x["username"] == "qbwc_user"} == {True}
    assert auth(client, "qbwc_user-client-b")[1] == r"C:\QB DATA\Client B.QBW"


@pytest.fixture()
def fresh(tmp_path):
    env = tmp_path / ".env"
    setup_core.ensure_env(env)
    from app.config import load_settings
    return TestClient(create_app(load_settings(env), env_file=env)), env


def test_settings_and_qwc_for_automatic_sync(fresh):
    client, env = fresh
    r = client.post("/api/settings/sync", json={"sync_when_closed": True, "sync_every_minutes": 30})
    q = r.json()["settings"]["quickbooks"]
    assert q["sync_when_closed"] is True and q["sync_every_minutes"] == 30 and q["logins"] == []
    assert setup_core.read_env(env)["QBWC_SYNC_WHEN_CLOSED"] == "true"
    assert client.app.state.service.settings.sync_when_closed is True
    assert client.post("/api/settings/sync", json={"sync_when_closed": "yes"}).status_code == 400
    main = client.get("/download/qwc").text
    other = client.get("/download/qwc", params={"name": "Client B"}).text
    assert "<UserName>qbwc_user</UserName>" in main
    assert "<UserName>qbwc_user-client-b</UserName>" in other and "<RunEveryNMinutes>30<" in other
    # the login name in the downloaded file is accepted by the service
    assert auth(client, "qbwc_user-client-b", setup_core.read_env(env)["QBWC_PASSWORD"])[1] == ""


def test_late_sync_warning(fresh, monkeypatch):
    client, _ = fresh
    db = client.app.state.db
    client.post("/api/settings/sync", json={"sync_every_minutes": 15})
    monkeypatch.setattr(db, "last_success", lambda: "2026-01-01T00:00:00+00:00")
    h = client.get("/api/status").json()["sync_health"]
    assert h["late"] is True and h["every_minutes"] == 15 and h["minutes_since_last"] > 1000
    from datetime import datetime, timezone
    monkeypatch.setattr(db, "last_success", lambda: datetime.now(timezone.utc).isoformat())
    assert client.get("/api/status").json()["sync_health"]["late"] is False
    client.post("/api/settings/sync", json={"sync_every_minutes": 0})
    monkeypatch.setattr(db, "last_success", lambda: "2026-01-01T00:00:00+00:00")
    assert client.get("/api/status").json()["sync_health"]["late"] is False  # manual sync: never "late"


def test_connection_error_explains_what_happened(tmp_path):
    app = create_app(make_settings(tmp_path))
    client = TestClient(app)
    run_as(client, "qbwc_user", r"C:\QB DATA\Sample.QBW")
    new = dataclasses.replace(app.state.settings, sync_when_closed=True)
    app.state.settings = app.state.service.settings = new
    ticket, path = auth(client)
    assert call(client, "connectionError", ticket=ticket, hresult="0x80040408",
                message="Could not start QuickBooks.") == "done"
    err = client.get("/api/status").json()["recent_runs"][0]["error_message"]
    assert "0x80040408" in err and r"open C:\QB DATA\Sample.QBW" in err and "Task Manager" in err
    app.state.settings = app.state.service.settings = dataclasses.replace(new, sync_when_closed=False)
    ticket, _ = auth(client)
    call(client, "connectionError", ticket=ticket, hresult="0x80040416", message="file not open")
    err = client.get("/api/status").json()["recent_runs"][0]["error_message"]
    assert "use the company file open in QuickBooks" in err and "Sync even when QuickBooks is closed" in err
