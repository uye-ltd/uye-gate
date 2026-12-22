from typing import Final

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

# Spans record query strings, and the login routes carry codes and states there.
UNTRACED_URLS: Final[str] = (
    "/live$,/ready$,/metrics$,^[a-z]+://[^/]*/auth/,^[a-z]+://[^/]*/internal/"
)


def configure_tracing(
    app: FastAPI,
    endpoint: str | None,
    service_name: str,
) -> TracerProvider | None:
    """Instrument HTTP requests and return the provider for caller-owned shutdown."""
    if endpoint is None:
        return None
    provider = TracerProvider(resource=Resource.create({SERVICE_NAME: service_name}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls=UNTRACED_URLS)
    return provider
