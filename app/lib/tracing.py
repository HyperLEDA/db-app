import contextlib
from collections.abc import Generator

import psycopg
import pydantic_settings as settings
import structlog
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http import trace_exporter
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind

from app.lib import config

log: structlog.stdlib.BoundLogger = structlog.get_logger()

_setup_done = False
_traced_copy: object | None = None


class TracingConfig(config.ConfigSettings):
    model_config = settings.SettingsConfigDict(env_prefix="TRACING_")

    endpoint: str = "http://localhost:4318/v1/traces"
    enabled: bool = False


def setup_tracing(service_name: str, cfg: TracingConfig) -> None:
    global _setup_done
    if not cfg.enabled:
        log.debug("tracing disabled", service_name=service_name)
        return
    if _setup_done:
        return

    provider = sdk_trace.TracerProvider(
        resource=Resource.create({"service.name": service_name}),
    )
    provider.add_span_processor(BatchSpanProcessor(trace_exporter.OTLPSpanExporter(endpoint=cfg.endpoint)))
    trace.set_tracer_provider(provider)

    PsycopgInstrumentor().instrument()
    instrument_psycopg_copy()
    _setup_done = True

    log.debug(
        "tracing setup complete",
        service_name=service_name,
        endpoint=cfg.endpoint,
    )


def _copy_statement(cursor: psycopg.Cursor[object], statement: object) -> str:
    if isinstance(statement, psycopg.sql.Composable):
        return statement.as_string(cursor)
    if isinstance(statement, bytes):
        return statement.decode("utf-8", "replace")
    return str(statement)


def _set_copy_span_attributes(span: trace.Span, cursor: psycopg.Cursor[object], statement: object) -> None:
    if not span.is_recording():
        return
    info = cursor.connection.info
    span.set_attribute("db.system", "postgresql")
    span.set_attribute("db.statement", _copy_statement(cursor, statement))
    span.set_attribute("db.name", info.dbname)
    span.set_attribute("db.user", info.user)
    span.set_attribute("net.peer.name", info.host)
    span.set_attribute("net.peer.port", info.port)


def instrument_psycopg_copy() -> None:
    global _traced_copy
    if psycopg.Cursor.copy is _traced_copy:
        return

    original_copy = psycopg.Cursor.copy
    tracer = trace.get_tracer("opentelemetry.instrumentation.psycopg")

    @contextlib.contextmanager
    def traced_copy(
        self: psycopg.Cursor[object],
        statement: object,
        params: object = None,
        *,
        writer: object = None,
    ) -> Generator[object]:
        with tracer.start_as_current_span("COPY", kind=SpanKind.CLIENT) as span:
            _set_copy_span_attributes(span, self, statement)
            with original_copy(self, statement, params, writer=writer) as copy:
                yield copy

    _traced_copy = traced_copy
    psycopg.Cursor.copy = traced_copy


def flush_tracing() -> None:
    provider = trace.get_tracer_provider()
    force_flush = getattr(provider, "force_flush", None)
    if callable(force_flush):
        force_flush()
