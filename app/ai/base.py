"""Provider-independent pieces of the AI layer.

Every AI provider (Gemini now; Claude and OpenAI later) implements the same
run() method, so the rest of the application never changes when the
provider is chosen on the Settings page (saved in .env).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .tools import Tool


class AIError(RuntimeError):
    """A problem talking to the AI provider; the message is safe to show the user."""


@dataclass
class HistoryTurn:
    role: str  # "user" | "assistant"
    text: str


@dataclass
class ToolCallRecord:
    name: str
    args: dict
    result: dict | None = None
    error: str | None = None


@dataclass
class ChatResult:
    answer: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    model: str = ""
    total_tokens: int | None = None


# execute(name, args) -> result dict; raises ToolError for bad calls
Executor = Callable[[str, dict], dict]


class ChatProvider(Protocol):
    name: str
    model: str

    def run(self, system: str, history: list[HistoryTurn], message: str,
            tools: list[Tool], execute: Executor) -> ChatResult: ...


def describe_param_limits(p: Any) -> str:
    bits = []
    if p.minimum is not None:
        bits.append(f"min {p.minimum:g}")
    if p.maximum is not None:
        bits.append(f"max {p.maximum:g}")
    if p.max_length is not None:
        bits.append(f"max {p.max_length} characters")
    return f" ({', '.join(bits)})" if bits else ""
