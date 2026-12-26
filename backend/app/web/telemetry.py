"""Optional traces. Off unless OTEL_ENDPOINT is set; `span` is then a cheap no-op."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace

from app.settings import Settings


def configure_tracing(st: Settings, service: str) -> None:
    if not st.otel_endpoint:
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{st.otel_endpoint.rstrip('/')}/v1/traces"))
    )
    trace.set_tracer_provider(provider)


@contextmanager
def span(name: str, **attrs: Any) -> Iterator[Any]:
    with trace.get_tracer("app").start_as_current_span(name) as s:
        for k, v in attrs.items():
            s.set_attribute(k, str(v))
        yield s
