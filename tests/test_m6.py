"""Stage 2 (v0.6) tests: settings file handling, setup wizard and settings API
(model choice and API key), request protection, .qwc downloads with a sync
schedule, and the company picker. No real network calls are made."""
from __future__ import annotations

import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import setup_core
from app.ai.chat import ChatService
from app.ai.tools import run_tool
from app.config import load_settings
from app.main import create_app

from .test_qbwc_protocol import call, full_responder, login, make_settings, run_session

KEY = "AIzaTESTKEY1234567890abcd"


# ---- settings file -------------------------------------------------------------------

def test_update_env_keeps_other_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# my comment\nQBWC_PASSWORD=secret\nGEMINI_MODEL=old\n", encoding="utf-8")
    setup_core.update_env(env, {"GEMINI_MODEL": "new", "GEMINI_API_KEY": "k"})
    text = env.read_text(encoding="utf-8")
    assert text.splitlines() == ["# my comment", "QBWC_PASSWORD=secret", "GEMINI_MODEL=new", "GEMINI_API_KEY=k"]
    with pytest.raises(ValueError):
        setup_core.update_env(env, {"GEMINI_API_KEY": "a\nQBWC_PASSWORD=x"})
    with pytest.raises(ValueError):
        setup_core.update_env(env, {"bad key": "x"})
    assert not list(tmp_path.glob(".env.*.tmp"))


def test_ensure_env_never_overwrites(tmp_path):
    env = tmp_path / ".env"
    first = setup_core.ensure_env(env)
    assert len(first["QBWC_PASSWORD"]) >= 20 and first["QBWC_FILE_ID"].startswith("{")
    setup_core.update_env(env, {"GEMINI_MODEL": "chosen"})
    second = setup_core.ensure_env(env)
    assert second["QBWC_PASSWORD"] == first["QBWC_PASSWORD"]
    assert second["GEMINI_MODEL"] == "chosen"


def test_file_wins_over_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    setup_core.ensure_env(env)
    monkeypatch.setenv("GEMINI_MODEL", "from-environment")
    setup_core.update_env(env, {"GEMINI_MODEL": "from-file"})
    s = load_settings(env)
    assert s.gemini_model == "from-file"
    assert s.data_dir == tmp_path / "data" and s.setup_done is False  # no key yet
    setup_core.update_env(env, {"GEMINI_API_KEY": KEY})
    assert load_settings(env).setup_done is True  # older installs with a key count as set up


def test_qwc_schedule_and_escaping(tmp_path):
    env = setup_core.ensure_env(tmp_path / ".env")
    plain = setup_core.qwc_text(env)
    assert "<Scheduler>" not in plain and "<IsReadOnly>false</IsReadOnly>" in plain
    timed = setup_core.qwc_text(env, "A & B <x>", setup_core.new_file_id(), 30)
    assert "<RunEveryNMinutes>30</RunEveryNMinutes>" in timed
    assert "A &amp; B &lt;x&gt;" in timed


# ---- wizard / settings API -------------------------------------------------------------

def fake_google(log=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append(request)
        if request.headers.get("x-goog-api-key") != KEY:
            return httpx.Response(400, json={"error": {"message": "API key not valid"}})
        if request.method == "GET" and request.url.path.endswith("/models"):
            gen = ["generateContent"]
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": gen},
                {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": gen},
                {"name": "models/gemini-3.8-pro", "supportedGenerationMethods": gen},
                {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": gen},
                {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
            ]})
        if "gemini-3.8-flash:" in request.url.path:
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
    return httpx.MockTransport(handler)


@pytest.fixture()
def fresh(tmp_path):
    """An app started the way the real program starts: from a .env file."""
    env = tmp_path / ".env"
    setup_core.ensure_env(env)
    app = create_app(load_settings(env), env_file=env)
    app.state.ai_transport = fake_google()
    return TestClient(app), env


def test_first_run_goes_to_wizard(fresh):
    client, _ = fresh
    for page in ("/", "/chat"):
        r = client.get(page, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert 'id="view-settings"' in client.get("/setup").text
    assert client.get("/settings").status_code == 200
    s = client.get("/api/settings").json()
    assert s["setup_done"] is False and s["ai"]["key_set"] is False and s["ai"]["key_hint"] == ""


def test_list_and_test_models(fresh):
    client, _ = fresh
    assert "Paste" in client.post("/api/settings/ai/models", json={}).json()["error"]
    bad = client.post("/api/settings/ai/models", json={"api_key": "wrongkey12345"})
    assert bad.status_code == 400 and "did not accept" in bad.json()["error"]
    assert "API key" in client.post("/api/settings/ai/models", json={"api_key": "has spaces in it"}).json()["error"]
    models = client.post("/api/settings/ai/models", json={"api_key": KEY}).json()["models"]
    assert set(models) == {"gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.8-pro"}  # tts/embeddings dropped
    ok = client.post("/api/settings/ai/test", json={"api_key": KEY, "model": "gemini-3.5-flash-lite"}).json()
    assert ok["ok"] is True and "Answered" in ok["message"]
    busy = client.post("/api/settings/ai/test", json={"api_key": KEY, "model": "gemini-3.8-flash"}).json()
    assert busy["ok"] is False and "Busy" in busy["message"]
    assert client.post("/api/settings/ai/test", json={"api_key": KEY, "model": "../x"}).status_code == 400


def test_save_ai_settings_applies_live_and_hides_key(fresh):
    client, env = fresh
    app = client.app
    old_provider = app.state.chat._get_provider() if app.state.settings.gemini_api_key else None
    r = client.post("/api/settings/ai", json={"provider": "gemini", "api_key": KEY,
                                              "model": "gemini-3.5-flash-lite",
                                              "fallbacks": ["gemini-3.8-flash", "gemini-3.5-flash-lite"]})
    assert r.status_code == 200, r.text
    s = r.json()["settings"]["ai"]
    assert s["key_set"] and s["key_hint"] == "…abcd" and s["fallbacks"] == ["gemini-3.8-flash"]
    assert KEY not in r.text and KEY not in client.get("/api/settings").text
    assert KEY not in client.get("/api/status").text and KEY not in client.get("/settings").text
    # written to the file and used immediately, without a restart
    saved = setup_core.read_env(env)
    assert saved["GEMINI_API_KEY"] == KEY and saved["GEMINI_FALLBACK_MODELS"] == "gemini-3.8-flash"
    assert app.state.settings.gemini_model == "gemini-3.5-flash-lite"
    provider = app.state.chat._get_provider()
    assert provider is not old_provider and provider.model == "gemini-3.5-flash-lite"
    assert app.state.service.settings is app.state.settings
    # blank key box keeps the saved key; new model replaces the provider
    r = client.post("/api/settings/ai", json={"provider": "gemini", "api_key": "", "model": "gemini-3.8-pro"})
    assert r.status_code == 200 and setup_core.read_env(env)["GEMINI_API_KEY"] == KEY
    assert app.state.chat._get_provider().model == "gemini-3.8-pro"
    # a restart reads the same values back
    assert load_settings(env).gemini_model == "gemini-3.8-pro"


@pytest.mark.parametrize("body,needle", [
    ({"provider": "openai", "api_key": KEY, "model": "m1"}, "Gemini or Anthropic Claude"),
    ({"provider": "gemini", "api_key": KEY, "model": ""}, "main model"),
    ({"provider": "gemini", "api_key": KEY, "model": "ok-model", "fallbacks": ["a1", "b1", "c1", "d1", "e1"]}, "at most 4"),
    ({"provider": "gemini", "api_key": KEY, "model": "ok-model", "fallbacks": ["bad name"]}, "Bad model"),
    ({"provider": "gemini", "model": "ok-model"}, "Paste your API key"),
])
def test_save_ai_validation(fresh, body, needle):
    client, env = fresh
    r = client.post("/api/settings/ai", json=body)
    assert r.status_code == 400 and needle in r.json()["error"]
    assert setup_core.read_env(env)["GEMINI_API_KEY"] == ""


def test_remove_key_and_finish_setup(fresh):
    client, env = fresh
    client.post("/api/settings/ai", json={"provider": "gemini", "api_key": KEY, "model": "gemini-3.5-flash-lite"})
    assert client.post("/api/setup/complete").json()["ok"]
    assert client.get("/", follow_redirects=False).status_code == 200
    assert setup_core.read_env(env)["SETUP_DONE"] == "true"
    r = client.post("/api/settings/ai/remove-key").json()
    assert r["settings"]["ai"]["key_set"] is False and setup_core.read_env(env)["GEMINI_API_KEY"] == ""
    assert "Settings" in client.get("/api/status").json()["ai"]["message"]


def test_sync_settings_and_qwc_downloads(fresh):
    client, env = fresh
    assert client.post("/api/settings/sync", json={"sync_every_minutes": 7}).status_code == 400
    assert client.post("/api/settings/sync", json={"save_raw_xml": "yes"}).status_code == 400
    r = client.post("/api/settings/sync", json={"sync_every_minutes": 30, "save_raw_xml": False})
    assert r.status_code == 200 and r.json()["settings"]["quickbooks"]["sync_every_minutes"] == 30
    assert client.app.state.settings.save_raw_xml is False
    assert client.app.state.service.settings.save_raw_xml is False
    main = client.get("/download/qwc")
    assert 'filename="qb-ai-insights.qwc"' in main.headers["content-disposition"]
    assert "<RunEveryNMinutes>30</RunEveryNMinutes>" in main.text
    file_id = setup_core.read_env(env)["QBWC_FILE_ID"]
    assert f"<FileID>{file_id}</FileID>" in main.text
    assert setup_core.read_env(env)["QBWC_PASSWORD"] not in main.text  # password never in the file
    other = client.get("/download/qwc", params={"name": 'Client "B"<script>'})
    assert 'filename="qb-ai-insights-client-bscript.qwc"' in other.headers["content-disposition"]
    assert "<AppName>QB AI Insights (Client Bscript)</AppName>" in other.text
    assert f"<FileID>{file_id}</FileID>" not in other.text
    assert re.search(r"<FileID>\{[0-9A-F-]{36}\}</FileID>", other.text)


def test_password_reveal_is_post_only(fresh):
    client, env = fresh
    assert client.get("/api/settings/qbwc-password").status_code == 405
    pw = client.post("/api/settings/qbwc-password").json()["password"]
    assert pw == setup_core.read_env(env)["QBWC_PASSWORD"]
    assert pw not in client.get("/api/settings").text


# ---- request protection ---------------------------------------------------------------

def test_other_websites_are_blocked(fresh):
    client, _ = fresh
    evil = {"Origin": "http://evil.example"}
    for url in ("/api/settings/qbwc-password", "/api/settings/ai/remove-key", "/api/sync/full-next",
                "/api/setup/complete", "/api/shutdown"):
        assert client.post(url, headers=evil).status_code == 403, url
    assert client.post("/api/chat", json={"message": "x"}, headers={"Referer": "http://evil.example/page"}).status_code == 403
    assert client.post("/api/settings/qbwc-password", headers={"Origin": "null"}).status_code == 403
    # our own pages are fine
    assert client.post("/api/settings/qbwc-password", headers={"Origin": "http://testserver"}).status_code == 200
    # DNS-rebinding: a page on another host name gets nothing, not even GETs
    for url in ("/api/status", "/export/vendors.csv", "/api/settings"):
        assert client.get(url, headers={"Host": "evil.example:8765"}).status_code == 403
    assert client.get("/api/status", headers={"Host": "localhost:8765"}).status_code == 200
    assert client.get("/api/status", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    assert client.get("/api/status", headers={"Host": "[::1]:8765"}).status_code == 200
    r = client.get("/settings")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"


def test_web_connector_still_works_with_protection(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    pct, _ = run_session(client, full_responder)
    assert pct == 100


def test_shutdown_hook(fresh):
    client, _ = fresh
    assert client.post("/api/shutdown").status_code == 400  # not running as a program
    stopped = []
    client.app.state.request_shutdown = lambda: stopped.append(True)
    assert client.get("/api/settings").json()["can_stop"] is True
    assert client.post("/api/shutdown").json()["ok"] and stopped == [True]


# ---- company picker ---------------------------------------------------------------------

def second_company_responder(qbxml: str) -> str:
    return full_responder(qbxml).replace("SIMULATED Sample Co &amp; Sons", "Second Client Ltd")


def run_second_session(client):
    from .test_qbwc_protocol import send
    ticket, _ = login(client)
    for _ in range(1000):
        req = send(client, ticket, strCompanyFileName=r"C:\QB DATA\Second.QBW")
        pct = int(call(client, "receiveResponseXML", ticket=ticket, response=second_company_responder(req),
                       hresult="", message=""))
        if pct == 100 or pct < 0:
            break
    call(client, "closeConnection", ticket=ticket)
    return pct


@pytest.fixture()
def two_companies(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    run_session(client, full_responder)
    assert run_second_session(client) == 100
    return client


def test_lookups_follow_the_chosen_company(two_companies):
    db = two_companies.app.state.db
    files = [c["company_file"] for c in db.companies()]
    assert files == [r"C:\QB DATA\Second.QBW", r"C:\QB DATA\Sample.QBW"]  # newest first
    assert run_tool(db, "get_company_overview", {})["company"]["company_name"] == "Second Client Ltd"
    first = run_tool(db, "get_company_overview", {}, company=r"C:\QB DATA\Sample.QBW")
    assert first["company"]["company_name"] == "SIMULATED Sample Co & Sons"
    with pytest.raises(Exception) as e:
        run_tool(db, "get_company_overview", {}, company=r"C:\nope.QBW")
    assert "selected company" in str(e.value)


def test_chat_and_pages_follow_the_chosen_company(two_companies, tmp_path):
    client = two_companies
    db = client.app.state.db
    seen = {}

    class Fake:
        name, model = "fake", "fake-1"

        def run(self, system, history, message, tools, execute):
            seen["system"] = system
            seen["overview"] = execute("get_company_overview", {})
            from app.ai.base import ChatResult
            return ChatResult("ok", [], self.model)

    settings = client.app.state.settings
    app2 = create_app(settings, chat_service=ChatService(settings, db, provider=Fake()))
    c2 = TestClient(app2)
    r = c2.post("/api/chat", json={"message": "who?", "company": r"C:\QB DATA\Sample.QBW"})
    assert r.status_code == 200, r.text
    assert "SIMULATED Sample Co" in seen["system"]
    assert seen["overview"]["company"]["company_name"] == "SIMULATED Sample Co & Sons"
    assert c2.post("/api/chat", json={"message": "who?", "company": "C:\\nope.QBW"}).status_code == 400
    # status page and exports
    st = c2.get("/api/status", params={"company": r"C:\QB DATA\Sample.QBW"}).json()
    assert st["selected_company"] == r"C:\QB DATA\Sample.QBW" and len(st["companies"]) == 2
    assert c2.get("/export/vendors.csv", params={"company": "C:\\nope.QBW"}).status_code == 404
    assert c2.get("/export/vendors.csv", params={"company": r"C:\QB DATA\Sample.QBW"}).status_code == 200


def test_one_web_app_for_every_view(fresh):
    client, _ = fresh
    client.post("/api/settings/ai", json={"provider": "gemini", "api_key": KEY, "model": "gemini-3.5-flash-lite"})
    client.post("/api/setup/complete")
    pages = {p: client.get(p, follow_redirects=False) for p in ("/", "/chat", "/status", "/data", "/settings", "/setup")}
    assert all(r.status_code == 200 for r in pages.values())
    assert len({r.text for r in pages.values()}) == 1  # the same single page
    page = pages["/"].text
    for view in ("view-chat", "view-status", "view-data", "view-settings"):
        assert f'id="{view}"' in page
    assert ".innerHTML" not in page and "insertAdjacentHTML" not in page  # server text is only ever inserted as text
    r = client.post("/api/sync/full-next", headers={"Accept": "application/json"})
    assert r.json() == {"ok": True}
    assert client.post("/api/sync/full-next", follow_redirects=False).headers["location"] == "/status"
