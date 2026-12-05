"""Create an extra Web Connector (.qwc) file for another QuickBooks company file.

Usage (PowerShell, from the project folder):
    .\\make_qwc.bat "Client B"

Writes qb-ai-insights-client-b.qwc with its own application name and FileID, so
the Web Connector can hold one entry per company file. It uses the same
username, password and address as your main .qwc, so nothing else changes.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from app.setup_core import new_file_id, qwc_text, read_env  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[1].strip():
        print('Give a short name for the company, e.g.  .\\make_qwc.bat "Client B"')
        return 1
    label = argv[1].strip()[:40]
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "company"
    env = read_env(BASE / ".env")
    for key in ("QBWC_USERNAME", "QBWC_OWNER_ID", "QBAI_PORT"):
        if not env.get(key):
            print(f"{key} missing from .env - run setup.bat first.")
            return 1
    out = BASE / f"qb-ai-insights-{slug}.qwc"
    user = f"{env.get('QBWC_USERNAME', 'qbwc_user')}-{slug[:40]}"
    out.write_text(qwc_text(env, f"QB AI Insights ({label})", new_file_id(),
                            int(env.get("QBWC_SYNC_EVERY_MINUTES") or 0), username=user), encoding="utf-8")
    print(f"Created {out.name}")
    print("Add it in the Web Connector (Add an Application) while that company file is open.")
    print("Use the same password as before (QBWC_PASSWORD in .env).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
