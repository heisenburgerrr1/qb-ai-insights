"""First-run setup and settings storage, used by the app itself (no scripts
or Notepad needed) and by the older setup.bat / make_qwc.bat helpers."""
from __future__ import annotations

import os
import re
import secrets
import tempfile
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    return values


def update_env(path: Path, updates: dict[str, str]) -> None:
    """Set keys in .env, keeping every other line and comment as it is.
    Written to a temporary file first and swapped in, so a crash never leaves
    a half-written settings file."""
    for k, v in updates.items():
        if not _KEY_RE.match(k):
            raise ValueError(f"Bad setting name {k!r}")
        if "\n" in v or "\r" in v:
            raise ValueError(f"Setting {k} cannot contain line breaks")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else [
        "# QB AI Insights settings. Keep this file private; never share or commit it."]
    pending = dict(updates)
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in pending:
            out.append(f"{key}={pending.pop(key)}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in pending.items()]
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)


def _guid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


def ensure_env(path: Path) -> dict[str, str]:
    """Create missing settings (random Web Connector password, IDs). Never
    overwrites values that already exist. Returns the full settings."""
    env = read_env(path)
    defaults = {
        "QBWC_USERNAME": "qbwc_user",
        "QBWC_PASSWORD": secrets.token_urlsafe(18),
        "QBAI_PORT": "8765",
        "QBXML_VERSION": "13.0",
        "SAVE_RAW_XML": "true",
        "QBWC_OWNER_ID": _guid(),
        "QBWC_FILE_ID": _guid(),
    }
    missing = {k: v for k, v in defaults.items() if not env.get(k)}
    for k, v in {"AI_PROVIDER": "gemini", "GEMINI_MODEL": "gemini-3.5-flash-lite",
                 "GEMINI_API_KEY": "", "GEMINI_FALLBACK_MODELS": ""}.items():
        if k not in env:
            missing[k] = v
    if missing:
        update_env(path, missing)
        env.update(missing)
    return env


def qwc_text(env: dict[str, str], app_name: str = "QB AI Insights (dev)", file_id: str | None = None,
             every_minutes: int = 0, username: str | None = None) -> str:
    """Web Connector file. every_minutes > 0 makes the Web Connector sync on
    its own (Auto-Run) at that interval. Extra company files get their own
    username (main name + "-" + short name) so the app knows which file each
    Web Connector row belongs to."""
    port = env.get("QBAI_PORT", "8765")
    readonly = "true" if env.get("QWC_IS_READONLY", "false").lower() == "true" else "false"
    scheduler = (f"\n  <Scheduler><RunEveryNMinutes>{int(every_minutes)}</RunEveryNMinutes></Scheduler>"
                 if every_minutes and every_minutes > 0 else "")
    return f"""<?xml version="1.0"?>
<QBWCXML>
  <AppName>{escape(app_name)}</AppName>
  <AppID></AppID>
  <AppURL>http://localhost:{escape(port)}/qbwc</AppURL>
  <AppDescription>Read-only AI insights prototype. Never changes QuickBooks data.</AppDescription>
  <AppSupport>http://localhost:{escape(port)}/support</AppSupport>
  <UserName>{escape(username or env.get('QBWC_USERNAME', 'qbwc_user'))}</UserName>
  <OwnerID>{escape(env['QBWC_OWNER_ID'])}</OwnerID>
  <FileID>{escape(file_id or env['QBWC_FILE_ID'])}</FileID>
  <QBType>QBFS</QBType>{scheduler}
  <IsReadOnly>{readonly}</IsReadOnly>
</QBWCXML>
"""


def new_file_id() -> str:
    return _guid()
