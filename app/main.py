"""Web application.

Routes
  POST /qbwc                 QuickBooks Web Connector talks to this (SOAP)
  GET  /qbwc                 friendly message if opened in a browser
  GET  / /chat /status /data /settings /setup
                             the web app (one page: ask, sync status, data and
                             exports, settings; /setup is the first-run wizard)
  GET  /api/status           status as JSON
  POST /api/chat             ask the AI a question (JSON)
  POST /api/sync/full-next   make the next sync re-read every list
  GET  /support              AppSupport page referenced by the .qwc file
  GET  /api/settings         current settings (the API key itself is never returned)
  POST /api/settings/...     check key, list/test models, save AI and sync settings
  GET  /download/qwc         Web Connector file for this app (or another company file)

Every request must use a localhost host name (blocks DNS-rebinding attacks from
web pages), and every POST except /qbwc must come from this app's own pages
(blocks other websites from triggering actions).
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import setup_core
from .ai.base import AIError
from .ai.chat import ChatService
from .ai.tools import ToolError
from .config import APP_VERSION, Settings, env_path, load_settings
from .db import Database
from .exports import DATASETS, ExportError, dataset_csv, report_csv
from .qbwc.service import QBWCService
from .qbwc.soap import SoapParseError, build_fault, build_response, parse_envelope

XML = "text/xml; charset=utf-8"
WEB = Path(__file__).parent / "web"
APP_HTML = (WEB / "app.html").read_text(encoding="utf-8")  # the whole web app (one page)

ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "testserver"}
_MODEL_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.\-]{1,80}$")
_KEY_CHARS = re.compile(r"^[A-Za-z0-9_\-.]{10,200}$")
SYNC_CHOICES = (0, 15, 30, 60, 120)

# AI providers the settings page can configure. Each keeps its own key and models,
# so switching provider never loses the other one's settings.
AI_PROVIDERS = {
    "gemini": {
        "name": "Google Gemini", "env_key": "GEMINI_API_KEY", "env_model": "GEMINI_MODEL",
        "env_fb": "GEMINI_FALLBACK_MODELS", "f_key": "gemini_api_key", "f_model": "gemini_model",
        "f_fb": "gemini_fallback_models", "key_url": "https://aistudio.google.com/app/apikey",
        "key_place": "Google AI Studio (Get API key)",
        "privacy": "With a free Google key (no billing), Google may use what is sent to improve its products. "
                   "Fine for the sample company. For real client data, use a key from a Google Cloud project "
                   "with billing turned on.",
        "fast_words": ["flash"], "fast_label": "Show only Flash models (fast and low-cost)",
    },
    "claude": {
        "name": "Anthropic Claude", "env_key": "ANTHROPIC_API_KEY", "env_model": "CLAUDE_MODEL",
        "env_fb": "CLAUDE_FALLBACK_MODELS", "f_key": "anthropic_api_key", "f_model": "claude_model",
        "f_fb": "claude_fallback_models", "key_url": "https://platform.claude.com/",
        "key_place": "the Claude Console (API keys)",
        "privacy": "A Claude API key comes from the Claude Console and is billed per use, separately from any "
                   "Claude.ai subscription. API use is covered by Anthropic's commercial terms; read them "
                   "before sending real client data.",
        "fast_words": ["haiku", "sonnet"], "fast_label": "Show only Haiku and Sonnet models (faster, lower-cost)",
    },
}


MAX_EXTRA_CHARS = 200_000
_KEEP_KEYS = ("chart", "download_url", "description", "source", "note", "as_of_utc", "totals",
              "totals_by_type", "totals_for_range", "totals_all_time", "company")


def _extra_json(result: dict) -> str:
    """What is stored with an answer so a saved chat shows its charts, download
    buttons and "Data used" again. Very large lookup results are cut down."""
    calls = result.get("tool_calls") or []
    extra = {"model": result.get("model"), "tool_calls": calls}
    text = json.dumps(extra, default=str)
    if len(text) <= MAX_EXTRA_CHARS:
        return text
    slim = []
    for c in calls:
        res = c.get("result") or {}
        small = {k: res[k] for k in _KEEP_KEYS if k in res}
        if isinstance(res.get("rows"), list):
            small["rows"] = res["rows"][:30]
            small["rows_truncated_in_history"] = len(res["rows"]) > 30
        slim.append({**c, "result": small})
    text = json.dumps({"model": result.get("model"), "tool_calls": slim}, default=str)
    if len(text) <= MAX_EXTRA_CHARS:
        return text
    bare = [{"name": c.get("name"), "args": c.get("args"), "error": c.get("error")} for c in calls]
    return json.dumps({"model": result.get("model"), "tool_calls": bare,
                       "note": "Lookup results were too large to keep in the history."}, default=str)


def _setup_logging(settings: Settings) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if any(getattr(h, "_qbai", False) for h in root.handlers):
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = RotatingFileHandler(settings.log_dir / "app.log", maxBytes=2_000_000, backupCount=3,
                             encoding="utf-8")
    fh.setFormatter(fmt)
    fh._qbai = True  # type: ignore[attr-defined]
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh._qbai = True  # type: ignore[attr-defined]
    root.addHandler(fh)
    root.addHandler(sh)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # never log request URLs/headers


def create_app(settings: Settings | None = None, chat_service: ChatService | None = None,
               env_file: Path | None = None) -> FastAPI:
    if settings is None:
        env_file = env_file or env_path()
        setup_core.ensure_env(env_file)  # first run: create password and IDs
        settings = load_settings(env_file)
    env_file = env_file or settings.data_dir.parent / ".env"
    _setup_logging(settings)
    db = Database(settings.db_path)
    service = QBWCService(settings, db)
    chat = chat_service or ChatService(settings, db)
    log = logging.getLogger("web")

    app = FastAPI(title="QB AI Insights", version=APP_VERSION, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.db = db
    app.state.service = service
    app.state.chat = chat
    app.state.env_file = env_file
    app.state.request_shutdown = None  # set by __main__ when running as a program
    app.state.ai_transport = None      # tests swap in a fake Google

    def cfg() -> Settings:
        return app.state.settings

    def save(env_updates: dict[str, str], **fields) -> Settings:
        """Write settings to .env and apply them immediately (no restart)."""
        setup_core.update_env(env_file, env_updates)
        new = dataclasses.replace(app.state.settings, **fields)
        app.state.settings = new
        service.settings = new
        chat.apply_settings(new)
        return new

    # ---- request protection ---------------------------------------------------------
    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = (request.headers.get("host") or "").lower()
        hostname = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if hostname not in ALLOWED_HOSTS:
            return Response("This app only answers on localhost.", status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path != "/qbwc":
            source = request.headers.get("origin") or request.headers.get("referer")
            if source and (source == "null" or urlsplit(source).netloc.lower() != host):
                log.warning("Blocked cross-site %s %s from %s", request.method, request.url.path, source)
                return Response("Blocked: request did not come from this app's pages.", status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    # ---- QuickBooks Web Connector ---------------------------------------------
    @app.post("/qbwc")
    async def qbwc_endpoint(request: Request) -> Response:
        body = await request.body()
        try:
            method, params = parse_envelope(body)
        except SoapParseError as exc:
            log.warning("Bad SOAP request: %s", exc)
            return Response(build_fault(str(exc)), status_code=500, media_type=XML)
        try:
            result = service.handle(method, params)
        except NotImplementedError as exc:
            log.warning(str(exc))
            return Response(build_fault(str(exc)), status_code=500, media_type=XML)
        except Exception:
            log.exception("Error handling QBWC method %s", method)
            return Response(build_fault("Internal error; see logs/app.log"), status_code=500, media_type=XML)
        return Response(build_response(method, result), media_type=XML)

    @app.get("/qbwc", response_class=HTMLResponse)
    def qbwc_get() -> str:
        return ("<p>This is the QuickBooks Web Connector endpoint. It is working; QBWC talks to it "
                'with SOAP POST requests. <a href="/">Back to status page</a></p>')

    @app.get("/support", response_class=HTMLResponse)
    def support() -> str:
        return "<h1>QB AI Insights</h1><p>Local development prototype. See README.md.</p>"

    # ---- status -----------------------------------------------------------------
    def _company_key(requested: str | None = None) -> str | None:
        companies = db.companies()
        if requested:
            return requested if any(c["company_file"] == requested for c in companies) else None
        return companies[0]["company_file"] if companies else None

    def _sync_health() -> dict:
        """Is automatic sync on schedule? Late = no successful sync for three
        intervals (Web Connector closed, QuickBooks closed, or a login prompt open)."""
        from datetime import datetime, timezone
        every = cfg().sync_every_minutes
        last = db.last_success()
        out = {"every_minutes": every, "when_closed": cfg().sync_when_closed, "late": False,
               "minutes_since_last": None}
        if last:
            try:
                mins = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() / 60
                out["minutes_since_last"] = int(mins)
                out["late"] = bool(every) and mins > every * 3 + 5
            except ValueError:
                pass
        return out

    def _status(company: str | None = None) -> dict:
        companies = db.companies()
        key = _company_key(company)
        runs = db.recent_runs(10)
        first, last = db.txn_date_range(key) if key else (None, None)
        return {
            "app_version": APP_VERSION,
            "last_successful_sync": db.last_success(),
            "sync_health": _sync_health(),
            "companies": companies,
            "selected_company": key,
            "lists": db.list_counts(key) if key else [],
            "transactions": db.txn_counts(key) if key else [],
            "transaction_dates": {"first": first, "last": last},
            "pl_months": [m[:7] for m in db.pl_periods(key)] if key else [],
            "reports": db.report_index(key) if key else [],
            "latest_run_problems": db.task_errors(runs[0]["id"]) if runs else [],
            "recent_runs": runs,
            "password_configured": bool(cfg().qbwc_password),
            "setup_done": cfg().setup_done,
            "datasets": [{"key": k, "label": v[3], "description": v[3], "dated": v[2] is not None,
                          "typed": v[0] in ("transactions", "transaction_lines")}
                         for k, v in DATASETS.items()],
            "ledger": db.ledger_summary(key) if key else None,
            "not_available": sorted(db.unsupported(key)) if key else [],
            "ai": chat.status(),
        }

    @app.get("/api/status")
    def api_status(request: Request) -> JSONResponse:
        return JSONResponse(_status(request.query_params.get("company")))

    # One web app for everything: chat, sync status, exports and settings.
    # The page shows the right view for the address it was opened at.
    def app_page():
        if not cfg().setup_done:
            return RedirectResponse("/setup", status_code=303)
        return HTMLResponse(APP_HTML)

    for path in ("/", "/chat", "/status", "/data", "/settings"):
        app.add_api_route(path, app_page, methods=["GET"], include_in_schema=False)

    @app.get("/chat/{chat_id}", include_in_schema=False)
    def chat_page(chat_id: int):
        return app_page()

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page() -> str:
        return APP_HTML

    @app.post("/api/sync/full-next")
    def full_next(request: Request):
        db.reset_sync_state()
        log.info("Incremental bookmarks cleared; next sync re-reads every list")
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"ok": True})
        return RedirectResponse("/status", status_code=303)

    # ---- CSV exports ---------------------------------------------------------------
    def _download(data: bytes, filename: str) -> Response:
        return Response(data, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/export/report/{report_key}/{period}.csv")
    def export_report(report_key: str, period: str, request: Request) -> Response:
        key = _company_key(request.query_params.get("company"))
        if not key:
            return Response("Nothing synced yet.", status_code=404)
        try:
            return _download(report_csv(db, key, report_key, period), f"{report_key}_{period}.csv")
        except ExportError as exc:
            return Response(str(exc), status_code=404)

    @app.get("/export/{name}.csv")
    def export_dataset(name: str, request: Request) -> Response:
        key = _company_key(request.query_params.get("company"))
        if not key:
            return Response("Nothing synced yet.", status_code=404)
        f, t = request.query_params.get("from"), request.query_params.get("to")
        tt = request.query_params.get("type")
        try:
            data = dataset_csv(db, key, name, f, t, tt)
        except ExportError as exc:
            return Response(str(exc), status_code=400)
        suffix = (f"_{tt}" if tt else "") + (f"_{f or 'start'}_to_{t or 'end'}" if (f or t) else "")
        return _download(data, f"{name}{suffix}.csv")

    # ---- AI chat ------------------------------------------------------------------
    @app.post("/api/chat")
    async def api_chat(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"error": "Request must be JSON."}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "Request must be a JSON object."}, status_code=400)
        try:
            history = payload.get("history") if isinstance(payload.get("history"), list) else []
            company = payload.get("company") if isinstance(payload.get("company"), str) else None
            chat_id = payload.get("chat_id")
            saved = None
            if chat_id is not None:
                if not isinstance(chat_id, int) or not (saved := db.get_chat(chat_id)):
                    raise ToolError("That conversation no longer exists. Start a new chat.")
                # A saved conversation keeps its company and its own history.
                company = saved["company_file"] or company
                history = [{"role": m["role"], "text": m["text"]} for m in saved["messages"]]
            message = str(payload.get("message", ""))
            result = chat.ask(message, history, company or None)
            if cfg().chat_history:
                if saved is None:
                    title = " ".join(message.split())[:80] or "Conversation"
                    chat_id = db.create_chat(company or _company_key(), title)
                db.add_chat_message(chat_id, "user", message.strip())
                db.add_chat_message(chat_id, "assistant", result["answer"], _extra_json(result))
                result["chat_id"] = chat_id
            return JSONResponse(result)
        except ToolError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except AIError as exc:
            log.warning("AI error: %s", exc)
            return JSONResponse({"error": str(exc)}, status_code=502)
        except Exception:
            log.exception("Chat failed")
            return JSONResponse({"error": "Internal error; see logs/app.log"}, status_code=500)

    # ---- chat history -----------------------------------------------------------------
    @app.get("/api/chats")
    def list_chats(request: Request) -> JSONResponse:
        requested = request.query_params.get("company")
        key = _company_key(requested) if requested else _company_key()
        return JSONResponse({"enabled": cfg().chat_history, "company": key,
                             "chats": db.list_chats(key) if key else db.list_chats(None)})

    @app.get("/api/chats/{chat_id}")
    def get_chat(chat_id: int) -> JSONResponse:
        saved = db.get_chat(chat_id)
        if not saved:
            return JSONResponse({"error": "Conversation not found."}, status_code=404)
        for m in saved["messages"]:
            extra = m.pop("extra_json", None)
            m["extra"] = json.loads(extra) if extra else None
        return JSONResponse(saved)

    @app.post("/api/chats/{chat_id}/delete")
    def delete_chat(chat_id: int) -> JSONResponse:
        if not db.delete_chat(chat_id):
            return JSONResponse({"error": "Conversation not found."}, status_code=404)
        log.info("Chat %s deleted", chat_id)
        return JSONResponse({"ok": True})

    @app.post("/api/chats/delete-all")
    def delete_all_chats() -> JSONResponse:
        n = db.delete_all_chats()
        log.info("All chat history deleted (%s conversations)", n)
        return JSONResponse({"ok": True, "deleted": n})

    # ---- setup wizard and settings ------------------------------------------------------
    def _provider_json(pid: str) -> dict:
        info, s = AI_PROVIDERS[pid], cfg()
        key = getattr(s, info["f_key"])
        return {"id": pid, "name": info["name"], "available": True,
                "key_set": bool(key), "key_hint": ("…" + key[-4:]) if len(key) >= 8 else ("set" if key else ""),
                "model": getattr(s, info["f_model"]), "fallbacks": list(getattr(s, info["f_fb"])),
                "key_url": info["key_url"], "key_place": info["key_place"], "privacy": info["privacy"],
                "fast_words": info["fast_words"], "fast_label": info["fast_label"]}

    def _settings_json() -> dict:
        s = cfg()
        providers = [_provider_json(p) for p in AI_PROVIDERS]
        active = next((p for p in providers if p["id"] == s.ai_provider), providers[0])
        return {
            "app_version": APP_VERSION,
            "setup_done": s.setup_done,
            "ai": {
                "provider": s.ai_provider,
                "providers": providers + [{"id": "openai", "name": "OpenAI (coming later)", "available": False}],
                # the active provider, at the top level for convenience
                "key_set": active["key_set"], "key_hint": active["key_hint"],
                "model": active["model"], "fallbacks": active["fallbacks"],
            },
            "quickbooks": {
                "username": s.qbwc_username,
                "password_set": bool(s.qbwc_password),
                "port": s.port,
                "sync_every_minutes": s.sync_every_minutes,
                "sync_choices": list(SYNC_CHOICES),
                "save_raw_xml": s.save_raw_xml,
                "sync_when_closed": s.sync_when_closed,
                "logins": [{"username": x["username"], "company_file": x["company_file"],
                            "last_seen": x["last_seen"], "shared": x["shared"]} for x in db.logins()],
            },
            "chat_history": s.chat_history,
            "settings_file": str(env_file),
            "data_folder": str(s.data_dir),
            "can_stop": app.state.request_shutdown is not None,
        }

    async def _json(request: Request) -> dict:
        try:
            body = await request.json()
        except Exception:
            body = None
        if not isinstance(body, dict):
            raise ToolError("Request must be a JSON object.")
        return body

    def _provider_from(body: dict) -> str:
        pid = str(body.get("provider") or cfg().ai_provider or "gemini")
        if pid not in AI_PROVIDERS:
            raise ToolError("Choose Google Gemini or Anthropic Claude; other providers are not available yet.")
        return pid

    def _key_from(body: dict, pid: str) -> str:
        """A key typed in the form, or the provider's saved key when the box is left blank."""
        typed = str(body.get("api_key") or "").strip()
        if typed:
            if not _KEY_CHARS.match(typed):
                raise ToolError("That does not look like an API key (letters, digits, - and _ only).")
            return typed
        saved = getattr(cfg(), AI_PROVIDERS[pid]["f_key"])
        if saved:
            return saved
        raise ToolError("Paste your API key first.")

    def _module(pid: str):
        from .ai import claude, gemini
        return {"gemini": gemini, "claude": claude}[pid]

    def _err(exc: Exception, status: int = 400) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=status)

    @app.get("/api/settings")
    def get_settings() -> JSONResponse:
        return JSONResponse(_settings_json())

    @app.post("/api/settings/ai/models")
    async def ai_models(request: Request) -> JSONResponse:
        try:
            body = await _json(request)
            pid = _provider_from(body)
            key = _key_from(body, pid)
            return JSONResponse({"provider": pid,
                                 "models": _module(pid).list_models(key, transport=app.state.ai_transport)})
        except (ToolError, AIError) as exc:
            return _err(exc)

    @app.post("/api/settings/ai/test")
    async def ai_test(request: Request) -> JSONResponse:
        try:
            body = await _json(request)
            pid = _provider_from(body)
            key = _key_from(body, pid)
            model = str(body.get("model") or "")
            if not _MODEL_NAME.match(model):
                raise ToolError("Pick a model to test.")
            return JSONResponse({"model": model, **_module(pid).test_model(key, model, transport=app.state.ai_transport)})
        except ToolError as exc:
            return _err(exc)

    @app.post("/api/settings/ai")
    async def ai_save(request: Request) -> JSONResponse:
        try:
            body = await _json(request)
            pid = _provider_from(body)
            key = _key_from(body, pid)
            model = str(body.get("model") or "")
            if not _MODEL_NAME.match(model):
                raise ToolError("Choose a main model.")
            raw = body.get("fallbacks") or []
            if not isinstance(raw, list) or len(raw) > 4:
                raise ToolError("Choose at most 4 backup models.")
            fallbacks = []
            for m in raw:
                m = str(m)
                if not _MODEL_NAME.match(m):
                    raise ToolError(f"Bad model name {m!r}.")
                if m != model and m not in fallbacks:
                    fallbacks.append(m)
        except ToolError as exc:
            return _err(exc)
        info = AI_PROVIDERS[pid]
        save({"AI_PROVIDER": pid, info["env_key"]: key, info["env_model"]: model,
              info["env_fb"]: ",".join(fallbacks)},
             ai_provider=pid, **{info["f_key"]: key, info["f_model"]: model, info["f_fb"]: tuple(fallbacks)})
        log.info("AI settings saved: %s / %s, backups %s", pid, model, fallbacks)
        return JSONResponse({"ok": True, "settings": _settings_json()})

    @app.post("/api/settings/ai/remove-key")
    async def ai_remove_key(request: Request) -> JSONResponse:
        try:
            body = await _json(request) if await request.body() else {}
            pid = _provider_from(body)
        except ToolError as exc:
            return _err(exc)
        info = AI_PROVIDERS[pid]
        save({info["env_key"]: ""}, **{info["f_key"]: ""})
        log.info("AI key removed for %s", pid)
        return JSONResponse({"ok": True, "settings": _settings_json()})

    @app.post("/api/settings/sync")
    async def sync_save(request: Request) -> JSONResponse:
        try:
            body = await _json(request)
            every = int(body.get("sync_every_minutes", cfg().sync_every_minutes))
            if every not in SYNC_CHOICES:
                raise ToolError(f"Sync interval must be one of {SYNC_CHOICES}.")
            flags = {}
            for name in ("save_raw_xml", "sync_when_closed", "chat_history"):
                value = body.get(name, getattr(cfg(), name))
                if not isinstance(value, bool):
                    raise ToolError(f"{name} must be true or false.")
                flags[name] = value
        except (ToolError, ValueError, TypeError) as exc:
            return _err(exc)
        tf = {True: "true", False: "false"}
        save({"QBWC_SYNC_EVERY_MINUTES": str(every), "SAVE_RAW_XML": tf[flags["save_raw_xml"]],
              "QBWC_SYNC_WHEN_CLOSED": tf[flags["sync_when_closed"]], "CHAT_HISTORY": tf[flags["chat_history"]]},
             sync_every_minutes=every, **flags)
        return JSONResponse({"ok": True, "settings": _settings_json()})

    @app.post("/api/settings/qbwc-password")
    def reveal_password() -> JSONResponse:
        # POST (not GET) so only this app's own pages can ask for it.
        return JSONResponse({"password": cfg().qbwc_password})

    @app.post("/api/setup/complete")
    def setup_complete() -> JSONResponse:
        save({"SETUP_DONE": "true"}, setup_done=True)
        return JSONResponse({"ok": True})

    @app.get("/download/qwc")
    def download_qwc(request: Request) -> Response:
        """The Web Connector file. ?name=Client+B makes one for another company
        file (its own FileID, so the Web Connector lists it separately)."""
        env = setup_core.read_env(env_file)
        env.setdefault("QBWC_USERNAME", cfg().qbwc_username)
        env["QBAI_PORT"] = str(cfg().port)
        if not env.get("QBWC_OWNER_ID") or not env.get("QBWC_FILE_ID"):
            env = {**setup_core.ensure_env(env_file), "QBAI_PORT": str(cfg().port)}
        label = re.sub(r"[^A-Za-z0-9 \-]", "", request.query_params.get("name", ""))[:40].strip()
        every = cfg().sync_every_minutes
        if label:
            slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "company"
            text = setup_core.qwc_text(env, f"QB AI Insights ({label})", setup_core.new_file_id(), every,
                                       username=f"{cfg().qbwc_username}-{slug[:40]}")
            filename = f"qb-ai-insights-{slug}.qwc"
        else:
            text = setup_core.qwc_text(env, every_minutes=every)
            filename = "qb-ai-insights.qwc"
        return Response(text, media_type="application/xml",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.post("/api/shutdown")
    def shutdown() -> JSONResponse:
        stop = app.state.request_shutdown
        if stop is None:
            return _err(ToolError("Stop it from the window where it is running (Ctrl+C)."))
        log.info("Stop requested from the settings page")
        stop()
        return JSONResponse({"ok": True})

    return app

