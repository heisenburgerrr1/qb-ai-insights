"""Start the app:  python -m app   (run.bat and the installed program do this).

* Listens on the loopback addresses only (127.0.0.1 and ::1), so nothing
  outside this computer can reach it. Both are bound because Windows may
  resolve "localhost" to either one.
* If the app is already running, it just opens the browser and exits, so
  clicking the Start-menu shortcut twice is harmless.
* Opens the browser at the setup wizard on first run, otherwise at the chat.
  --no-browser (used by auto-start at Windows sign-in) skips that.
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser

import httpx
import uvicorn

from . import setup_core
from .config import APP_NAME, APP_VERSION, env_path, load_settings
from .main import create_app


def _loopback_sockets(port: int) -> list[socket.socket] | None:
    sockets = []
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
            if family == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            if sys.platform == "win32":
                # Refuse to share the port with another program.
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
            s.bind((host, port))
            s.set_inheritable(True)
            sockets.append(s)
        except OSError:
            if family == socket.AF_INET:
                for x in sockets:
                    x.close()
                return None
            # IPv6 loopback unavailable: fine, IPv4 is enough.
    return sockets


def _already_running(port: int) -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/api/settings", timeout=3, trust_env=False,
                      headers={"Host": f"localhost:{port}"})
        return r.status_code == 200 and "app_version" in r.json()
    except Exception:
        return False


def _open(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> None:
    # The installed program has no console window: give print() and logging
    # somewhere harmless to write (the real log is logs/app.log).
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    parser = argparse.ArgumentParser(prog="qb-ai-insights", description=APP_NAME)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)

    env_file = env_path()
    setup_core.ensure_env(env_file)          # first run: password and IDs
    settings = load_settings(env_file)
    base = f"http://localhost:{settings.port}"
    start_page = base + ("/chat" if settings.setup_done else "/setup")

    sockets = _loopback_sockets(settings.port)
    if sockets is None:
        if _already_running(settings.port):
            print(f"{APP_NAME} is already running: {base}/")
            if not args.no_browser:
                _open(start_page)
            return
        print(f"ERROR: port {settings.port} is used by another program. "
              f"Change QBAI_PORT in {env_file} and restart.")
        sys.exit(1)

    app = create_app(settings, env_file=env_file)
    config = uvicorn.Config(app, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    app.state.request_shutdown = lambda: setattr(server, "should_exit", True)

    print(f"\n  {APP_NAME} v{APP_VERSION} running.")
    print(f"  Status page:  {base}/")
    print(f"  AI chat:      {base}/chat")
    print(f"  Settings:     {base}/settings")
    print(f"  Settings file: {env_file}")
    print("  Keep this window open while syncing. Press Ctrl+C to stop.\n")
    if not args.no_browser:
        threading.Timer(1.2, _open, args=(start_page,)).start()
    server.run(sockets=sockets)


if __name__ == "__main__":
    main()
