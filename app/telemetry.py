"""One trace span per LLM call, named and tagged after the OpenTelemetry GenAI semantic conventions.

Every chat or streamed call records the provider, model, token counts, latency and estimated cost as
`gen_ai.*` attributes. When the OpenTelemetry SDK is installed and OTEL_EXPORTER_OTLP_ENDPOINT (or
OTEL_TRACES_EXPORTER=console) is set, spans go to any OTel backend (Jaeger, Langfuse, Datadog,
Grafana Tempo). Otherwise they are kept in a small in-process buffer and logged as one JSON line each,
so cost and latency stay visible in development without extra services.

The GenAI conventions are still marked as in development upstream; only the widely supported
attributes are used: gen_ai.operation.name, gen_ai.provider.name, gen_ai.request.model,
gen_ai.request.max_tokens, gen_ai.usage.input_tokens and gen_ai.usage.output_tokens.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from .llm import LLM, LLMResponse, Message, Tool, Usage

log = logging.getLogger("vsme.telemetry")


def cost_eur(input_tokens: int, output_tokens: int) -> float:
    """Estimated cost from the prices in .env (EUR per million tokens). Zero when no prices are set."""
    price_in = float(os.environ.get("LLM_PRICE_INPUT_EUR_PER_MTOK", "0") or 0)
    price_out = float(os.environ.get("LLM_PRICE_OUTPUT_EUR_PER_MTOK", "0") or 0)
    return round((input_tokens * price_in + output_tokens * price_out) / 1_000_000, 6)


@dataclass
class SpanRecord:
    name: str
    attributes: dict[str, Any] = field(default_factory=dict)
    start: float = field(default_factory=time.time)
    duration_ms: float = 0.0
    error: str | None = None


class Recorder:
    """Sends spans to OpenTelemetry when it is configured, else keeps the last `size` in memory."""

    def __init__(self, size: int = 500):
        self.recent: deque[SpanRecord] = deque(maxlen=size)
        self._tracer = self._otel_tracer()

    @staticmethod
    def _otel_tracer():
        wanted = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_TRACES_EXPORTER") == "console"
        if not wanted or os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
            return None
        try:
            from opentelemetry import trace
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
        except ImportError:
            log.warning("OpenTelemetry is configured but not installed: pip install '.[otel]'")
            return None
        provider = TracerProvider(resource=Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME", "vsme-report-copilot")}))
        if os.environ.get("OTEL_TRACES_EXPORTER") == "console":
            exporter = ConsoleSpanExporter()
        else:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter()
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        return trace.get_tracer("vsme-report-copilot")

    @contextmanager
    def span(self, name: str, attributes: dict[str, Any]) -> Iterator[SpanRecord]:
        record = SpanRecord(name, dict(attributes))
        otel = self._tracer.start_span(name, attributes=attributes) if self._tracer else None
        started = time.perf_counter()
        try:
            yield record
        except Exception as exc:
            record.error = f"{type(exc).__name__}: {exc}"
            record.attributes["error.type"] = type(exc).__name__
            raise
        finally:
            record.duration_ms = round((time.perf_counter() - started) * 1000, 1)
            if otel is not None:
                otel.set_attributes({k: v for k, v in record.attributes.items() if v is not None})
                otel.end()
            self.recent.append(record)
            log.info(json.dumps({"span": record.name, "duration_ms": record.duration_ms, **record.attributes}, default=str))


class TracedLLM:
    """Wraps any LLM client; the rest of the app does not know it is being traced."""

    def __init__(self, inner: LLM, recorder: Recorder):
        self.inner = inner
        self.recorder = recorder
        self.provider = getattr(inner, "provider", None) or ("anthropic" if type(inner).__name__.startswith("Anthropic") else type(inner).__name__)

    @property
    def model(self) -> str:
        return self.inner.model

    @property
    def last_stream_usage(self) -> Usage:
        return getattr(self.inner, "last_stream_usage", None) or Usage()

    def _attributes(self, max_tokens: int) -> dict[str, Any]:
        return {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": self.provider,
            "gen_ai.request.model": self.model,
            "gen_ai.request.max_tokens": max_tokens,
        }

    @staticmethod
    def _usage(record: SpanRecord, input_tokens: int, output_tokens: int) -> None:
        record.attributes["gen_ai.usage.input_tokens"] = input_tokens
        record.attributes["gen_ai.usage.output_tokens"] = output_tokens
        record.attributes["app.cost_eur"] = cost_eur(input_tokens, output_tokens)

    def chat(self, system: str, messages: list[Message], tools: list[Tool] | None = None, max_tokens: int = 4096) -> LLMResponse:
        with self.recorder.span(f"chat {self.model}", self._attributes(max_tokens)) as record:
            response = self.inner.chat(system, messages, tools, max_tokens=max_tokens)
            self._usage(record, response.input_tokens, response.output_tokens)
            record.attributes["app.tool_calls"] = len(response.tool_calls)
            return response

    def stream(self, system: str, messages: list[Message], max_tokens: int = 4096) -> Iterator[str]:
        with self.recorder.span(f"chat {self.model}", {**self._attributes(max_tokens), "app.streaming": True}) as record:
            first = None
            started = time.perf_counter()
            for chunk in self.inner.stream(system, messages, max_tokens=max_tokens):
                if first is None:
                    first = round((time.perf_counter() - started) * 1000, 1)
                    record.attributes["app.time_to_first_token_ms"] = first
                yield chunk
            usage = getattr(self.inner, "last_stream_usage", None) or Usage()
            self._usage(record, usage.input_tokens, usage.output_tokens)
