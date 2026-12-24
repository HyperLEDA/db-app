import contextlib
from collections.abc import Generator, Iterator
from types import SimpleNamespace
from unittest import mock

import psycopg
import pytest
from opentelemetry.trace import SpanKind

from app.lib import tracing


class _RecordingSpan:
    def __init__(self) -> None:
        self.attributes: dict[str, object] = {}
        self.ended = False

    def is_recording(self) -> bool:
        return True

    def set_attribute(self, key: str, value: object) -> None:
        self.attributes[key] = value


@pytest.fixture
def traced_copy(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, object, _RecordingSpan]]]:
    recorded: list[tuple[str, object, _RecordingSpan]] = []

    @contextlib.contextmanager
    def start_as_current_span(name: str, kind: object = None) -> Generator[_RecordingSpan]:
        span = _RecordingSpan()
        recorded.append((name, kind, span))
        try:
            yield span
        finally:
            span.ended = True

    tracer = mock.Mock()
    tracer.start_as_current_span.side_effect = start_as_current_span
    monkeypatch.setattr(tracing.trace, "get_tracer", lambda _name: tracer)

    original_copy = psycopg.Cursor.copy

    @contextlib.contextmanager
    def fake_copy(
        _self: object,
        _statement: object,
        _params: object = None,
        **_kwargs: object,
    ) -> Generator[mock.Mock]:
        yield mock.Mock()

    psycopg.Cursor.copy = fake_copy
    tracing.instrument_psycopg_copy()
    try:
        yield recorded
    finally:
        psycopg.Cursor.copy = original_copy


def _cursor() -> mock.Mock:
    cursor = mock.Mock()
    cursor.connection.info = SimpleNamespace(dbname="leda", user="leda", host="ledadb", port=5432)
    return cursor


def test_copy_creates_sql_span(traced_copy: list[tuple[str, object, _RecordingSpan]]) -> None:
    statement = "COPY records_staging (id, table_id) FROM STDIN (FORMAT BINARY)"
    with psycopg.Cursor.copy(_cursor(), statement):
        pass

    assert len(traced_copy) == 1
    name, kind, span = traced_copy[0]
    assert name == "COPY"
    assert kind == SpanKind.CLIENT
    assert span.ended
    assert span.attributes["db.system"] == "postgresql"
    assert span.attributes["db.statement"] == statement
    assert span.attributes["db.name"] == "leda"
    assert span.attributes["db.user"] == "leda"
    assert span.attributes["net.peer.name"] == "ledadb"
    assert span.attributes["net.peer.port"] == 5432


def test_copy_span_lasts_until_copy_finishes(traced_copy: list[tuple[str, object, _RecordingSpan]]) -> None:
    with psycopg.Cursor.copy(_cursor(), "COPY t FROM STDIN"):
        assert len(traced_copy) == 1
        assert traced_copy[0][2].ended is False

    assert traced_copy[0][2].ended is True
