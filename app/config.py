"""Application settings.

Settings live in a `.env` file in the app's home folder:
  * running from the project folder (run.bat / python -m app): the project folder
  * running as the installed Windows program: %LOCALAPPDATA%\\QB AI Insights
    (Program Files is read-only, so data, logs and settings live per user)

The setup wizard and settings page write this file for you; nobody needs to
edit it by hand. Values in the file always win over older values already in
the process environment, so changes made in the settings page apply at once.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

APP_VERSION = "0.9.0"
APP_NAME = "QB AI Insights"

FROZEN = bool(getattr(sys, "frozen", False))  # True inside the packaged .exe
# Read-only program files (code, web pages). In the packaged app PyInstaller
# unpacks them into sys._MEIPASS.
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def app_home() -> Path:
    """Writable folder for .env, data, logs and .qwc files."""
    if os.getenv("QBAI_HOME"):
        return Path(os.environ["QBAI_HOME"])
    if FROZEN:
        base = os.getenv("LOCALAPPDATA") or str(Path.home())
        return Path(base) / APP_NAME
    return Path(__file__).resolve().parent.parent


def env_path() -> Path:
    return app_home() / ".env"


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    qbwc_username: str
    qbwc_password: str
    port: int
    data_dir: Path
    log_dir: Path
    # qbXML spec version to put in <?qbxml version="..."?>. Canadian editions
    # from 2008 onward use the same numeric versions as the US editions.
    qbxml_version: str
    # Keep raw qbXML responses in SQLite. Helpful while developing against
    # the sample company; turn off for real client data.
    save_raw_xml: bool
    # AI settings. Keys live only in .env on this machine; they are never
    # sent to the browser.
    ai_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_models: tuple[str, ...] = ()
    anthropic_api_key: str = ""
    claude_model: str = "claude-sonnet-5-5"
    claude_fallback_models: tuple[str, ...] = ()
    ai_max_tool_rounds: int = 10
    sync_every_minutes: int = 0       # 0 = manual; written into new .qwc files
    setup_done: bool = True   # load_settings() works out the real value from .env
    chat_history: bool = True       # save conversations on this computer
    sync_when_closed: bool = False  # tell the Web Connector which company file to open

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"


def load_settings(env_file: Path | None = None) -> Settings:
    path = env_file or env_path()
    values = dict(os.environ)
    if path.exists():
        values.update({k: v for k, v in dotenv_values(path, encoding="utf-8-sig").items() if v is not None})
    get = values.get
    home = path.parent
    data_dir = Path(get("QBAI_DATA_DIR") or home / "data")
    log_dir = Path(get("QBAI_LOG_DIR") or home / "logs")
    key = (get("GEMINI_API_KEY") or "").strip()
    return Settings(
        qbwc_username=get("QBWC_USERNAME", "qbwc_user"),
        qbwc_password=get("QBWC_PASSWORD", ""),
        port=int(get("QBAI_PORT", "8765")),
        data_dir=data_dir,
        log_dir=log_dir,
        qbxml_version=get("QBXML_VERSION", "13.0"),
        save_raw_xml=_bool(get("SAVE_RAW_XML"), True),
        ai_provider=(get("AI_PROVIDER") or "gemini").strip().lower(),
        gemini_api_key=key,
        gemini_model=(get("GEMINI_MODEL") or "gemini-3.8-flash").strip(),
        gemini_fallback_models=tuple(
            m.strip() for m in (get("GEMINI_FALLBACK_MODELS") or "").split(",") if m.strip()),
        anthropic_api_key=(get("ANTHROPIC_API_KEY") or "").strip(),
        claude_model=(get("CLAUDE_MODEL") or "claude-sonnet-5-5").strip(),
        claude_fallback_models=tuple(
            m.strip() for m in (get("CLAUDE_FALLBACK_MODELS") or "").split(",") if m.strip()),
        ai_max_tool_rounds=int(get("AI_MAX_TOOL_ROUNDS", "10")),
        sync_every_minutes=int(get("QBWC_SYNC_EVERY_MINUTES") or 0),
        # Existing installs that already have a key are treated as set up.
        setup_done=_bool(get("SETUP_DONE"), bool(key or (get("ANTHROPIC_API_KEY") or "").strip())),
        chat_history=_bool(get("CHAT_HISTORY"), True),
        sync_when_closed=_bool(get("QBWC_SYNC_WHEN_CLOSED"), False),
    )
