"""Create .env (first run only) and write the QuickBooks Web Connector .qwc file.

Used by setup.bat. The installed app does the same thing itself on first start,
and its setup page replaces the manual steps.
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from app.setup_core import ensure_env, qwc_text, read_env  # noqa: E402

ENV = BASE / ".env"
QWC = BASE / "qb-ai-insights.qwc"

__all__ = ["read_env", "main"]


def main() -> int:
    if sys.version_info < (3, 10):
        print("Python 3.10 or newer is required.")
        return 1
    env = ensure_env(ENV)
    every = int(env.get("QBWC_SYNC_EVERY_MINUTES") or 0)
    QWC.write_text(qwc_text(env, every_minutes=every), encoding="utf-8")
    print()
    print("=" * 64)
    print(f" Web Connector file : {QWC}")
    print(f" QBWC username      : {env['QBWC_USERNAME']}")
    print(f" QBWC password      : {env['QBWC_PASSWORD']}")
    print("   (type this password into the Web Connector's Password box)")
    print(" Next: double-click run.bat - the browser opens the setup page.")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
