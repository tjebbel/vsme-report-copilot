"""A scripted stand-in for the LLM, so the SaaS can be tested without an API key."""
from __future__ import annotations

from app.llm import LLMResponse, ToolCall, Usage


class ScriptedLLM:
    model = "scripted-model"

    def __init__(self, replies: list[LLMResponse] | None = None, drafts: list[str] | None = None, fail: bool = False):
        self.replies = list(replies or [])
        self.drafts = list(drafts or [])
        self.fail = fail
        self.calls = []
        self.streams = 0
        self.last_stream_usage = Usage()

    def chat(self, system, messages, tools=None, max_tokens=4096) -> LLMResponse:
        self.calls.append((system, list(messages), tools))
        return self.replies.pop(0)

    def stream(self, system, messages, max_tokens=4096):
        self.streams += 1
        self.calls.append((system, list(messages), None))
        if self.fail:
            raise RuntimeError("upstream timeout")
        text = self.drafts.pop(0) if self.drafts else "The company reports its data as entered."
        words = text.split(" ")
        for i, word in enumerate(words):
            yield word + (" " if i < len(words) - 1 else "")
        self.last_stream_usage = Usage(120, 45)


def call(name: str, **arguments) -> LLMResponse:
    return LLMResponse("", [ToolCall(f"call-{name}", name, arguments)], 50, 10)


def answer(text: str) -> LLMResponse:
    return LLMResponse(text, [], 50, 20)
