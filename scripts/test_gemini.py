"""Quick Gemini connection check (run with test_gemini.bat).

1. Lists the Flash models your API key can use.
2. Sends a tiny "reply OK" request to GEMINI_MODEL (or a model name given on
   the command line) and reports how long it took.

Prints no part of your API key.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

BASE = "https://generativelanguage.googleapis.com/v1beta"
ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str], transport: httpx.BaseTransport | None = None) -> int:
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    models = argv[1:] or [(os.getenv("GEMINI_MODEL") or "gemini-3.8-flash").strip()]
    if not key:
        print("GEMINI_API_KEY is empty in .env")
        return 1

    client = httpx.Client(base_url=BASE, headers={"x-goog-api-key": key},
                          timeout=120, transport=transport)

    print("Models available to your key (Flash family, generateContent):")
    try:
        r = client.get("/models", params={"pageSize": 200})
        if r.status_code != 200:
            print(f"  could not list models: HTTP {r.status_code} {r.text[:300]}")
        else:
            names = sorted(
                m["name"].removeprefix("models/") for m in r.json().get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", [])
                and "flash" in m.get("name", "")
            )
            for n in names:
                print("  ", n)
            for model in models:
                if model not in names:
                    print(f"\n  NOTE: {model!r} is not in this list.")
    except httpx.HTTPError as exc:
        print(f"  could not list models: {exc}")

    worst = 0
    for model in models:
        worst = max(worst, _test(client, model))
    return worst


def _test(client: httpx.Client, model: str) -> int:
    print(f"\nTesting {model} ...")
    started = time.monotonic()
    try:
        r = client.post(f"/models/{model}:generateContent",
                        json={"contents": [{"role": "user", "parts": [{"text": "Reply with the word OK."}]}]})
    except httpx.TimeoutException:
        print(f"  NO ANSWER after {time.monotonic() - started:.0f} s (timed out)")
        return 2
    except httpx.HTTPError as exc:
        print(f"  could not connect: {exc}")
        return 2
    took = time.monotonic() - started
    if r.status_code != 200:
        print(f"  FAILED after {took:.1f} s: HTTP {r.status_code} {r.text[:400]}")
        return 3
    parts = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    print(f"  OK in {took:.1f} s. Model replied: {text[:80]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
