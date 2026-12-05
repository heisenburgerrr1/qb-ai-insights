"""Anthropic Claude provider (Messages API with tool use).

Same contract as the Gemini provider: the model only chooses which read-only
lookups to run; Python runs them and does all the maths. The API key is sent
only to api.anthropic.com and never to the browser.

Protocol: POST /v1/messages with `tools` (name, description, input_schema).
When stop_reason is "tool_use", the assistant turn is sent back unchanged and a
user turn carries one tool_result block per tool_use block (matching
tool_use_id). 529 (overloaded), 500 and 503 and timeouts mean "busy": the
backup models are tried in order.
"""
from __future__ import annotations

import json
import logging
import re
import time

import httpx

from .base import AIError, ChatResult, Executor, HistoryTurn, ToolCallRecord, describe_param_limits
from .tools import Tool, ToolError

log = logging.getLogger("ai.claude")

BASE_URL = "https://api.anthropic.com/v1"
API_VERSION = "2023-06-01"
MAX_TOKENS = 4096
_MODEL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.\-]{1,80}$")


class ModelBusy(AIError):
    """The model is overloaded or slow; another model may work."""


def _headers(api_key: str) -> dict:
    return {"x-api-key": api_key, "anthropic-version": API_VERSION, "content-type": "application/json"}


def _error_detail(r: httpx.Response) -> str:
    try:
        return str((r.json().get("error") or {}).get("message", ""))[:300]
    except ValueError:
        return ""


class ClaudeProvider:
    name = "claude"

    def __init__(self, api_key: str, model: str, max_rounds: int = 10,
                 transport: httpx.BaseTransport | None = None, timeout: float = 90.0,
                 fallback_models: list[str] | None = None):
        if not api_key:
            raise AIError("No Claude API key yet. Open Settings, choose Anthropic Claude and paste your key.")
        for m in [model, *(fallback_models or [])]:
            if not _MODEL_RE.match(m or ""):
                raise AIError(f"Claude model name {m!r} does not look like a model name.")
        self.model = model
        self.fallback_models = [m for m in (fallback_models or []) if m != model]
        self.max_rounds = max_rounds
        self._client = httpx.Client(base_url=BASE_URL, timeout=timeout, transport=transport,
                                    headers=_headers(api_key))

    @staticmethod
    def _tool(tool: Tool) -> dict:
        props = {}
        for p in tool.params:
            schema: dict = {"type": p.type, "description": p.description + describe_param_limits(p)}
            if p.enum:
                schema["enum"] = list(p.enum)
            if p.type == "array":
                schema["items"] = {"type": p.items_type or "string"}
            props[p.name] = schema
        return {"name": tool.name, "description": tool.description,
                "input_schema": {"type": "object", "properties": props,
                                 "required": [p.name for p in tool.params if p.required]}}

    def _post(self, model: str, body: dict) -> dict:
        try:
            r = self._client.post("/messages", json={**body, "model": model})
        except httpx.TimeoutException as exc:
            raise ModelBusy(f"{model} took too long to answer.") from exc
        except httpx.HTTPError as exc:
            raise AIError(f"Could not reach Claude: {exc}") from exc
        if r.status_code == 200:
            return r.json()
        detail = _error_detail(r)
        if r.status_code in (500, 503, 529):
            raise ModelBusy(f"{model} is unavailable (HTTP {r.status_code}): {detail}")
        hints = {
            401: "The Claude API key was not accepted.",
            403: "This Claude API key is not allowed to use this model.",
            404: f"Model {model!r} was not found. Open Settings, click Check key and list models, "
                 "and pick a model from the list.",
            429: "Claude rate limit or spending limit reached. Wait a minute, or check your limits in the Claude Console.",
            413: "The request was too large for Claude.",
        }
        hint = hints.get(r.status_code, f"Claude returned HTTP {r.status_code}.")
        raise AIError(f"{hint} Details from Anthropic: {detail}".strip())

    def run(self, system: str, history: list[HistoryTurn], message: str,
            tools: list[Tool], execute: Executor) -> ChatResult:
        """Try the main model, then each backup if Anthropic reports it busy.
        Lookups are read-only, so repeating a question on another model is safe."""
        problems = []
        for model in [self.model, *self.fallback_models]:
            try:
                return self._run_once(model, system, history, message, tools, execute)
            except ModelBusy as exc:
                log.warning("Claude model busy, trying next: %s", exc)
                problems.append(str(exc))
        tip = ("" if self.fallback_models else
               " Tip: in Settings, tick one or two backup models so another one is tried automatically.")
        raise AIError("Claude is busy right now. " + " | ".join(problems) +
                      " Try again in a minute, or choose another main model in Settings." + tip)

    def _run_once(self, model: str, system: str, history: list[HistoryTurn], message: str,
                  tools: list[Tool], execute: Executor) -> ChatResult:
        messages: list[dict] = []
        for t in history:
            if not t.text:
                continue
            role = "user" if t.role == "user" else "assistant"
            if messages and messages[-1]["role"] == role:  # the API needs alternating turns
                messages[-1]["content"] += "\n\n" + t.text
            else:
                messages.append({"role": role, "content": t.text})
        if messages and messages[0]["role"] == "assistant":
            messages.insert(0, {"role": "user", "content": "(earlier conversation)"})
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"] += "\n\n" + message
        else:
            messages.append({"role": "user", "content": message})
        body = {"max_tokens": MAX_TOKENS, "system": system, "messages": messages,
                "tools": [self._tool(t) for t in tools]}

        records: list[ToolCallRecord] = []
        tokens = 0
        for round_no in range(self.max_rounds + 1):
            data = self._post(model, body)
            usage = data.get("usage") or {}
            tokens += int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            content = data.get("content") or []
            calls = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
            if data.get("stop_reason") != "tool_use" or not calls:
                text = "".join(b.get("text", "") for b in content
                               if isinstance(b, dict) and b.get("type") == "text").strip()
                if not text:
                    raise AIError(f"Claude returned an empty answer (stop_reason={data.get('stop_reason')}).")
                return ChatResult(text, records, model, tokens or None)
            if round_no == self.max_rounds:
                return ChatResult("I needed more lookup steps than allowed for one question. "
                                  "Try asking something narrower.", records, model, tokens or None)
            body["messages"].append({"role": "assistant", "content": content})  # unchanged
            results = []
            for call in calls:
                name = str(call.get("name", ""))
                args = call.get("input") or {}
                try:
                    result = execute(name, args)
                    records.append(ToolCallRecord(name, args, result=result))
                    results.append({"type": "tool_result", "tool_use_id": call.get("id"),
                                    "content": json.dumps(result, default=str)})
                except ToolError as exc:
                    records.append(ToolCallRecord(name, args, error=str(exc)))
                    results.append({"type": "tool_result", "tool_use_id": call.get("id"),
                                    "content": str(exc), "is_error": True})
            body["messages"].append({"role": "user", "content": results})
        raise AIError("Unexpected end of conversation loop.")  # pragma: no cover


# ---- helpers for the settings page -------------------------------------------------

def list_models(api_key: str, transport: httpx.BaseTransport | None = None) -> list[str]:
    """Claude models this key can use, newest first (as Anthropic lists them)."""
    if not api_key:
        raise AIError("Paste an API key first.")
    names: list[str] = []
    after = None
    with httpx.Client(base_url=BASE_URL, timeout=20, transport=transport, headers=_headers(api_key)) as client:
        for _ in range(10):  # pages
            params = {"limit": 100, **({"after_id": after} if after else {})}
            try:
                r = client.get("/models", params=params)
            except httpx.HTTPError as exc:
                raise AIError(f"Could not reach Anthropic: {exc}") from exc
            if r.status_code in (400, 401, 403):
                raise AIError("Anthropic did not accept this API key. Copy it again from the Claude Console.")
            if r.status_code != 200:
                raise AIError(f"Anthropic returned HTTP {r.status_code} when listing models.")
            data = r.json()
            for m in data.get("data", []):
                mid = str(m.get("id", ""))
                if mid.startswith("claude") and m.get("lifecycle", "active") != "retired" and _MODEL_RE.match(mid):
                    names.append(mid)
            if not data.get("has_more") or not data.get("last_id"):
                break
            after = data["last_id"]
    return list(dict.fromkeys(names))


def test_model(api_key: str, model: str, transport: httpx.BaseTransport | None = None) -> dict:
    """Send a tiny request and report whether the model answered, and how fast."""
    if not _MODEL_RE.match(model or ""):
        return {"ok": False, "message": "That does not look like a model name."}
    with httpx.Client(base_url=BASE_URL, timeout=30, transport=transport, headers=_headers(api_key)) as client:
        started = time.monotonic()
        try:
            r = client.post("/messages", json={"model": model, "max_tokens": 10,
                                               "messages": [{"role": "user", "content": "Reply with the word OK."}]})
        except httpx.TimeoutException:
            return {"ok": False, "message": "No answer within 30 seconds (busy or unavailable)."}
        except httpx.HTTPError as exc:
            return {"ok": False, "message": f"Could not reach Anthropic: {exc}"}
    took = round(time.monotonic() - started, 1)
    if r.status_code == 200:
        return {"ok": True, "seconds": took, "message": f"Answered in {took} s"}
    friendly = {401: "Key not accepted", 404: "Not available to this key", 429: "Rate or spending limit reached",
                529: "Busy right now (overloaded)", 500: "Anthropic error", 503: "Unavailable right now"}.get(
        r.status_code, f"HTTP {r.status_code}")
    return {"ok": False, "message": f"{friendly}. {_error_detail(r)[:160]}".strip()}
