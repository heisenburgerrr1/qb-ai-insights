"""Google Gemini provider (REST generateContent with function calling).

Flow for one question:
  1. Send the conversation plus the list of allowed tools.
  2. If Gemini replies with functionCall parts, run each tool locally and send
     the results back as functionResponse parts.
  3. Repeat until Gemini answers with text (or the round limit is reached).

The model's own turns are sent back exactly as received, which preserves any
thoughtSignature values newer Gemini models require.
"""
from __future__ import annotations

import logging
import re

import httpx

from .base import AIError, ChatResult, Executor, HistoryTurn, ToolCallRecord, describe_param_limits
from .tools import Tool, ToolError

log = logging.getLogger("ai.gemini")

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_MODEL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.\-]{1,80}$")


class ModelBusy(AIError):
    """Model overloaded (503/500/504) or too slow; another model may work."""


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, max_rounds: int = 6,
                 transport: httpx.BaseTransport | None = None, timeout: float = 45.0,
                 fallback_models: list[str] | None = None):
        if not api_key:
            raise AIError("No AI key yet (GEMINI_API_KEY is empty). Open Settings and paste your API key.")
        for m in [model, *(fallback_models or [])]:
            if not _MODEL_RE.match(m):
                raise AIError(f"Gemini model name {m!r} does not look like a model name.")
        self.model = model
        self.fallback_models = [m for m in (fallback_models or []) if m != model]
        self.max_rounds = max_rounds
        self._client = httpx.Client(
            base_url=BASE_URL, timeout=timeout, transport=transport,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        )

    # ---- schema conversion ---------------------------------------------------
    @staticmethod
    def _declaration(tool: Tool) -> dict:
        decl: dict = {"name": tool.name, "description": tool.description}
        if tool.params:
            props = {}
            for p in tool.params:
                schema: dict = {"type": p.type, "description": p.description + describe_param_limits(p)}
                if p.enum:
                    schema["enum"] = list(p.enum)
                if p.type == "array":
                    schema["items"] = {"type": p.items_type or "string"}
                props[p.name] = schema
            decl["parameters"] = {"type": "object", "properties": props,
                                  "required": [p.name for p in tool.params if p.required]}
        return decl

    # ---- HTTP -------------------------------------------------------------------
    def _post(self, model: str, body: dict) -> dict:
        try:
            r = self._client.post(f"/models/{model}:generateContent", json=body)
        except httpx.TimeoutException as exc:
            raise ModelBusy(f"{model} took too long to answer.") from exc
        except httpx.HTTPError as exc:
            raise AIError(f"Could not reach Gemini: {exc}") from exc
        if r.status_code == 200:
            return r.json()
        try:
            detail = r.json().get("error", {}).get("message", "")
        except ValueError:
            detail = r.text[:300]
        hints = {
            400: "Gemini rejected the request (an invalid API key also shows up as 400).",
            401: "The Gemini API key was not accepted.",
            403: "This API key is not allowed to use the Gemini API or this model.",
            404: f"Model {model!r} was not found. Open Settings, click Check key & list models, "
                 "and pick a model from the list.",
            429: "Gemini quota or rate limit reached. Wait a minute, or check your limits in "
                 "Google AI Studio.",
        }
        if r.status_code in (500, 503, 504):
            raise ModelBusy(f"{model} is unavailable (HTTP {r.status_code}): {detail}")
        hint = hints.get(r.status_code, f"Gemini returned HTTP {r.status_code}.")
        raise AIError(f"{hint} Details from Google: {detail}".strip())

    # ---- conversation loop ------------------------------------------------------
    def run(self, system: str, history: list[HistoryTurn], message: str,
            tools: list[Tool], execute: Executor) -> ChatResult:
        """Try GEMINI_MODEL, then each fallback model if Google reports it busy.
        Tools are read-only, so repeating a question on another model is safe."""
        problems = []
        for model in [self.model, *self.fallback_models]:
            try:
                return self._run_once(model, system, history, message, tools, execute)
            except ModelBusy as exc:
                log.warning("Gemini model busy, trying next: %s", exc)
                problems.append(str(exc))
        tip = ("" if self.fallback_models else
               " Tip: in Settings, tick one or two backup models so another one is tried automatically.")
        raise AIError("Gemini is busy right now. " + " | ".join(problems) +
                      " Try again in a minute, or choose another main model in Settings." + tip)

    def _run_once(self, model: str, system: str, history: list[HistoryTurn], message: str,
                  tools: list[Tool], execute: Executor) -> ChatResult:
        contents = [
            {"role": "user" if t.role == "user" else "model", "parts": [{"text": t.text}]}
            for t in history if t.text
        ]
        contents.append({"role": "user", "parts": [{"text": message}]})
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "tools": [{"functionDeclarations": [self._declaration(t) for t in tools]}],
            "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}},
        }

        records: list[ToolCallRecord] = []
        total_tokens = 0
        for round_no in range(self.max_rounds + 1):
            data = self._post(model, body)
            total_tokens += int((data.get("usageMetadata") or {}).get("totalTokenCount") or 0)

            candidates = data.get("candidates") or []
            if not candidates:
                reason = (data.get("promptFeedback") or {}).get("blockReason", "unknown reason")
                raise AIError(f"Gemini returned no answer ({reason}).")
            candidate = candidates[0]
            content = candidate.get("content") or {}
            parts = content.get("parts") or []
            calls = [p["functionCall"] for p in parts if isinstance(p, dict) and "functionCall" in p]

            if not calls:
                text = "".join(p.get("text", "") for p in parts
                               if isinstance(p, dict) and not p.get("thought")).strip()
                if not text:
                    raise AIError(f"Gemini returned an empty answer "
                                  f"(finishReason={candidate.get('finishReason')}).")
                return ChatResult(text, records, model, total_tokens or None)

            if round_no == self.max_rounds:
                return ChatResult(
                    "I needed more lookup steps than allowed for one question. "
                    "Try asking something narrower.", records, model, total_tokens or None)

            content.setdefault("role", "model")
            body["contents"].append(content)  # verbatim, keeps thoughtSignature
            response_parts = []
            for call in calls:
                name = str(call.get("name", ""))
                args = call.get("args") or {}
                try:
                    result = execute(name, args)
                    payload = {"result": result}
                    records.append(ToolCallRecord(name, args, result=result))
                except ToolError as exc:
                    payload = {"error": str(exc)}
                    records.append(ToolCallRecord(name, args, error=str(exc)))
                fr = {"name": name, "response": payload}
                if call.get("id"):
                    fr["id"] = call["id"]
                response_parts.append({"functionResponse": fr})
            body["contents"].append({"role": "user", "parts": response_parts})

        raise AIError("Unexpected end of conversation loop.")  # pragma: no cover


# ---- helpers for the settings page -------------------------------------------------

_SKIP_WORDS = ("tts", "image", "embedding", "aqa", "imagen", "veo", "live", "audio", "omni")


def list_models(api_key: str, transport: httpx.BaseTransport | None = None) -> list[str]:
    """Gemini text models this key can use for chat, newest-looking first."""
    if not api_key:
        raise AIError("Paste an API key first.")
    with httpx.Client(base_url=BASE_URL, timeout=20, transport=transport,
                      headers={"x-goog-api-key": api_key}) as client:
        try:
            r = client.get("/models", params={"pageSize": 200})
        except httpx.HTTPError as exc:
            raise AIError(f"Could not reach Google: {exc}") from exc
    if r.status_code in (400, 401, 403):
        raise AIError("Google did not accept this API key. Copy it again from Google AI Studio.")
    if r.status_code != 200:
        raise AIError(f"Google returned HTTP {r.status_code} when listing models.")
    names = []
    for m in r.json().get("models", []):
        name = m.get("name", "").removeprefix("models/")
        if ("generateContent" in m.get("supportedGenerationMethods", []) and name.startswith("gemini")
                and not any(w in name for w in _SKIP_WORDS)):
            names.append(name)
    return sorted(set(names), reverse=True)


def test_model(api_key: str, model: str, transport: httpx.BaseTransport | None = None) -> dict:
    """Send a tiny request and report whether the model answered, and how fast."""
    import time
    if not _MODEL_RE.match(model or ""):
        return {"ok": False, "message": "That does not look like a model name."}
    with httpx.Client(base_url=BASE_URL, timeout=30, transport=transport,
                      headers={"x-goog-api-key": api_key}) as client:
        started = time.monotonic()
        try:
            r = client.post(f"/models/{model}:generateContent", json={
                "contents": [{"role": "user", "parts": [{"text": "Reply with the word OK."}]}]})
        except httpx.TimeoutException:
            return {"ok": False, "message": "No answer within 30 seconds (busy or unavailable)."}
        except httpx.HTTPError as exc:
            return {"ok": False, "message": f"Could not reach Google: {exc}"}
    took = round(time.monotonic() - started, 1)
    if r.status_code == 200:
        return {"ok": True, "seconds": took, "message": f"Answered in {took} s"}
    try:
        detail = r.json().get("error", {}).get("message", "")
    except ValueError:
        detail = ""
    friendly = {404: "Not available to this key", 429: "Quota or rate limit reached",
                503: "Busy right now (high demand)"}.get(r.status_code, f"HTTP {r.status_code}")
    return {"ok": False, "message": f"{friendly}. {detail[:160]}".strip()}
