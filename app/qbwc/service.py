"""The QBWC conversation, one method per SOAP call.

  QBWC                                   this service
  ----                                   ------------
  serverVersion() / clientVersion()  ->  our version / "" (accept)
  authenticate(user, password)       ->  [ticket, ""]  ("" = use the open company file)
  sendRequestXML(ticket, ...)        ->  next read-only query (Host, Company, Accounts,
                                         Customers page 1..n, Vendors page 1..n)
  receiveResponseXML(ticket, xml)    ->  percent done (100 when every task is finished)
  closeConnection(ticket)            ->  summary message

Errors: a negative receiveResponseXML result or an empty sendRequestXML
result makes QBWC call getLastError(ticket), show the text, then call
closeConnection.
"""
from __future__ import annotations

import hmac
import logging
import re
import threading
import uuid
from dataclasses import dataclass, field

from ..config import APP_VERSION, Settings
from ..db import Database
from . import requests as qbreq
from .parsers import parse_company_ret, parse_host_ret, parse_response_set
from .sync_tasks import SyncTask, TaskError, build_session_tasks

log = logging.getLogger("qbwc")
_SUFFIX_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def _connection_hint(detail: str, named_file: bool) -> str:
    """Plain advice for the usual reasons QuickBooks can't be reached."""
    low = detail.lower()
    if "could not start quickbooks" in low:
        return ("Usual causes: a QuickBooks process is still running in the background (end QBW.exe in "
                "Task Manager), QuickBooks or the Web Connector set to 'Run as administrator' (run both "
                "normally), or QuickBooks showing a message at start-up that nobody can click (sample "
                "company files always do; updates and login windows can too).")
    if not named_file:
        return ("Open the company file in QuickBooks, or turn on 'Sync even when QuickBooks is closed' in "
                "Settings after one sync with QuickBooks open.")
    return "Check that QuickBooks allows this app to access the file even when QuickBooks isn't running."


@dataclass
class Session:
    ticket: str
    run_id: int
    username: str = ""
    requested_file: str = ""   # company file named in authenticate ("" = the open one)
    tasks: list[SyncTask] = field(default_factory=list)
    company_file: str = ""
    qbxml_version: str = ""
    request_counter: int = 0
    requests_sent: int = 0
    responses_ok: int = 0
    awaiting: SyncTask | None = None
    last_error: str = ""
    started: bool = False

    @property
    def current(self) -> SyncTask | None:
        for t in self.tasks:
            if t.done:
                continue
            if t.skip:  # nothing to ask QuickBooks (e.g. no deletions to check yet)
                t.done = True
                continue
            return t
        return None

    @property
    def failed_tasks(self) -> list[SyncTask]:
        return [t for t in self.tasks if t.failed or getattr(t, "failed_reports", None)]

    @property
    def finished(self) -> bool:
        return self.started and self.current is None

    def percent(self) -> int:
        if self.finished:
            return 100
        done = sum(1 for t in self.tasks if t.done)
        return max(1, min(99, int(done * 100 / max(1, len(self.tasks)))))


class QBWCService:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    # ---- dispatch -----------------------------------------------------------
    def handle(self, method: str, params: dict[str, str]):
        handler = {
            "serverVersion": self.server_version,
            "clientVersion": self.client_version,
            "authenticate": self.authenticate,
            "sendRequestXML": self.send_request_xml,
            "receiveResponseXML": self.receive_response_xml,
            "getLastError": self.get_last_error,
            "connectionError": self.connection_error,
            "closeConnection": self.close_connection,
        }.get(method)
        if handler is None:
            raise NotImplementedError(f"Unsupported QBWC method: {method}")
        return handler(params)

    # ---- version handshake ----------------------------------------------------
    def server_version(self, params) -> str:
        return f"QB AI Insights {APP_VERSION}"

    def client_version(self, params) -> str:
        log.info("QBWC client version %s", params.get("strVersion", "?"))
        return ""  # empty = OK, carry on to authenticate

    # ---- authenticate --------------------------------------------------------
    def authenticate(self, params) -> list[str]:
        user = params.get("strUserName", "")
        password = params.get("strPassword", "")
        ticket = str(uuid.uuid4())

        if not self.settings.qbwc_password:
            log.error("QBWC_PASSWORD is not set in .env; refusing all connections")
            run_id = self.db.start_run(ticket, status="rejected")
            self.db.finish_run(run_id, "rejected", "QBWC_PASSWORD is not set; restart the app to create one")
            return [ticket, "nvu"]

        user_ok = self._known_user(user)
        pass_ok = hmac.compare_digest(password.encode(), self.settings.qbwc_password.encode())
        if not (user_ok and pass_ok):
            log.warning("Rejected QBWC login for user %r", user)
            run_id = self.db.start_run(ticket, status="rejected")
            self.db.finish_run(run_id, "rejected", "Invalid QBWC username or password")
            return [ticket, "nvu"]

        run_id = self.db.start_run(ticket)
        with self._lock:
            self._sessions[ticket] = Session(ticket, run_id, username=user)
        # "" = use whichever company file is open in QuickBooks. With "sync while
        # QuickBooks is closed" on, give the Web Connector the file this login
        # synced last, so it can open it in the background (QuickBooks must allow
        # this app to log in automatically).
        company = self.db.login_company(user) if self.settings.sync_when_closed else None
        with self._lock:
            self._sessions[ticket].requested_file = company or ""
        log.info("QBWC authenticated as %s; run %s started%s", user, run_id,
                 f" (company file {company})" if company else "")
        return [ticket, company or ""]

    def _known_user(self, user: str) -> bool:
        """The main login, or one of the per-company logins in extra .qwc files
        (main name + "-" + short name). All use the same password."""
        base = self.settings.qbwc_username
        if hmac.compare_digest(user.encode(), base.encode()):
            return True
        return user.startswith(base + "-") and bool(_SUFFIX_RE.match(user[len(base) + 1:]))

    # ---- request / response loop ---------------------------------------------
    def _session(self, ticket: str) -> Session | None:
        with self._lock:
            return self._sessions.get(ticket)

    def _choose_version(self, major: str, minor: str) -> str:
        wanted = self.settings.qbxml_version
        try:
            offered = float(f"{int(major)}.{int(minor or 0)}")
            if offered < float(wanted):
                return f"{int(major)}.{int(minor or 0)}"
        except (TypeError, ValueError):
            pass
        return wanted

    def _start(self, session: Session, params) -> None:
        session.company_file = params.get("strCompanyFileName", "")
        if session.company_file and session.username:
            self.db.remember_login(session.username, session.company_file)
        country = params.get("qbXMLCountry", "")
        major = params.get("qbXMLMajorVers", "")
        minor = params.get("qbXMLMinorVers", "")
        session.qbxml_version = self._choose_version(major, minor)
        log.info(
            "Company file %r, QBWC-reported country %s, QB max qbXML %s.%s, using %s",
            session.company_file, country, major, minor, session.qbxml_version,
        )
        self.db.update_run(
            session.run_id, company_file=session.company_file, qbxml_country=country,
            qbxml_major=major, qbxml_minor=minor, qbxml_version_used=session.qbxml_version,
        )
        hcp = params.get("strHCPResponse", "")
        if hcp.strip():
            self._store_hcp(session, hcp)
        session.tasks = build_session_tasks(self.db, session.company_file)
        session.started = True

    def _store_hcp(self, session: Session, xml: str) -> None:
        """QBWC's first call includes Host/Company/Preferences results; keep them."""
        try:
            results = parse_response_set(xml)
        except Exception as exc:
            log.warning("Could not parse strHCPResponse: %s", exc)
            return
        self.db.save_raw(session.run_id, "strHCPResponse",
                         "; ".join(f"{r.name}:{r.status_code}" for r in results),
                         xml if self.settings.save_raw_xml else None)
        key = session.company_file or "(open company file)"
        for r in results:
            if r.name == "HostQueryRs" and r.ok and (host := parse_host_ret(r.element)):
                self.db.upsert_host(key, host)
            elif r.name == "CompanyQueryRs" and r.ok and (company := parse_company_ret(r.element)):
                self.db.upsert_company(key, company, session.run_id)

    def send_request_xml(self, params) -> str:
        session = self._session(params.get("ticket", ""))
        if session is None:
            log.warning("sendRequestXML with unknown ticket")
            return ""  # QBWC will call getLastError

        if not session.started:
            self._start(session, params)

        task = session.current
        if task is None:
            session.last_error = "No more requests in this session."
            return ""

        session.request_counter += 1
        try:
            body = task.next_request(str(session.request_counter))
            qbxml = qbreq.wrap_request_set(session.qbxml_version, body)
            names = qbreq.assert_read_only(qbxml)
        except (qbreq.ReadOnlyViolation, ValueError) as exc:
            session.last_error = f"Blocked by read-only guard: {exc}"
            log.error(session.last_error)
            return ""

        session.awaiting = task
        session.requests_sent += 1
        self.db.update_run(session.run_id, requests_sent=session.requests_sent)
        log.info("Sending %s (%s)", task.label, ", ".join(names))
        return qbxml

    def receive_response_xml(self, params) -> int:
        session = self._session(params.get("ticket", ""))
        if session is None:
            return -1

        hresult = params.get("hresult", "")
        message = params.get("message", "")
        task = session.awaiting
        session.awaiting = None
        label = task.label if task else "unknown"

        if task is None:
            session.last_error = "Received a response that was not requested."
            return self._fail(session, label)
        if hresult:
            error = f"QuickBooks error {hresult} on {label}: {message}"
            return self._task_problem(session, task, error)

        response = params.get("response", "")
        try:
            results = parse_response_set(response)
        except Exception as exc:
            return self._task_problem(session, task, f"Could not parse {label} response: {exc}")

        summary = "; ".join(f"{r.name}:{r.status_code}" for r in results) or "no Rs elements"
        self.db.save_raw(session.run_id, label, summary,
                         response if self.settings.save_raw_xml else None)

        if len(results) != 1:
            return self._task_problem(session, task, f"{label}: expected one response, got {len(results)}")
        rs = results[0]
        if not rs.ok:
            return self._task_problem(session, task, (
                f"{rs.name} failed: statusCode={rs.status_code} "
                f"severity={rs.status_severity} message={rs.status_message}"))

        try:
            task.handle(rs)
        except (TaskError, ValueError) as exc:
            return self._task_problem(session, task, f"{label}: {exc}")
        except Exception:
            log.exception("Unexpected error storing %s", label)
            return self._task_problem(session, task, f"{label}: internal error, see logs/app.log")

        session.responses_ok += 1
        self.db.update_run(session.run_id, responses_ok=session.responses_ok)
        return self._progress(session)

    def _progress(self, session: Session) -> int:
        if session.finished:
            failed = session.failed_tasks
            if failed:
                names = ", ".join(t.label for t in failed)
                self.db.finish_run(session.run_id, "partial", f"Some data could not be read: {names}")
                log.warning("Run %s finished with problems in: %s", session.run_id, names)
            else:
                self.db.finish_run(session.run_id, "success")
                log.info("Run %s finished successfully", session.run_id)
            return 100
        return session.percent()

    def _task_problem(self, session: Session, task: SyncTask, error: str) -> int:
        """Optional tasks (transactions, reports) are skipped with a recorded
        error; anything else stops the session. A request QuickBooks says it does
        not support at all (statusCode 1030) is remembered and skipped quietly on
        later syncs instead of showing up as a problem every time."""
        key = getattr(task, "state_key", None)
        if (task.optional and "statusCode=1030" in error and key
                and not hasattr(task, "skip_failed_request")):
            self.db.mark_unsupported(task.company_file, key)
            log.info("%s is not available in this QuickBooks edition; skipped from now on (%s)", task.label, error)
            task.done = True
            return self._progress(session)
        if task.optional and hasattr(task, "skip_failed_request"):
            what, retried = task.skip_failed_request(error)  # this one request only
            if retried:
                log.warning("%s (%s)", error, what)
            else:
                log.error("%s (skipped %s; the rest of the sync continues)", error, what)
                self.db.record_task_error(session.run_id, f"{task.label}: {what}", error)
            return self._progress(session)
        if task.optional:
            log.error("%s (skipped; the rest of the sync continues)", error)
            self.db.record_task_error(session.run_id, task.label, error)
            task.failed = True
            task.done = True
            return self._progress(session)
        session.last_error = error
        return self._fail(session, task.label)

    def _fail(self, session: Session, label: str) -> int:
        log.error(session.last_error)
        self.db.finish_run(session.run_id, "error", session.last_error)
        return -1

    # ---- errors and close ------------------------------------------------------
    def get_last_error(self, params) -> str:
        session = self._session(params.get("ticket", ""))
        if session is None:
            return "Unknown or expired session ticket."
        return session.last_error or "Unknown error."

    def connection_error(self, params) -> str:
        session = self._session(params.get("ticket", ""))
        detail = f"{params.get('hresult') or ''} {params.get('message') or ''}".strip()
        msg = f"QBWC could not connect to QuickBooks: {detail}."
        if session:
            msg += (f" The app asked it to open {session.requested_file}." if session.requested_file else
                    " The app asked it to use the company file open in QuickBooks.")
        msg += " " + _connection_hint(detail, bool(session and session.requested_file))
        log.error(msg)
        if session:
            session.last_error = msg
            self.db.finish_run(session.run_id, "error", msg)
        return "done"

    def close_connection(self, params) -> str:
        ticket = params.get("ticket", "")
        with self._lock:
            session = self._sessions.pop(ticket, None)
        if session is None:
            return "OK"
        self.db.finish_run(session.run_id, "error", session.last_error or "Closed before completion")
        if session.finished:
            lists = ", ".join(f"{t.label} {t.records}" for t in session.tasks[2:5])
            txns = sum(t.records for t in session.tasks if getattr(t, "txn_type", None))
            msg = f"OK - synced {lists}, transactions {txns}."
            if session.failed_tasks:
                msg += " Problems: " + ", ".join(t.label for t in session.failed_tasks) + \
                       " (see status page)."
            return msg
        return f"Closed: {session.last_error or 'session ended early'}"
