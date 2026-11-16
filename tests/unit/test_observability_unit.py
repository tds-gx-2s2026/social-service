import asyncio
import errno
import io
import json
import logging
import threading
from time import perf_counter
from unittest.mock import MagicMock
from uuid import UUID

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from opentelemetry import baggage, propagate, trace
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from psycopg2 import ProgrammingError
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2

from app import auth, main, notification_dispatcher, observability
from app.auth import get_current_user, verify_internal_service
from app.observability import BUCKETS, initialize_telemetry, telemetry_config

ENV = {
    "OTEL_ENABLED": "true",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "https://otlp.example.invalid/otlp",
    "OTEL_EXPORTER_OTLP_AUTHORIZATION": "Basic ZmFrZTpmYWtl",
}
TRACE_ID = "1234567890abcdef1234567890abcdef"
PARENT_ID = "1234567890abcdef"
REQUEST_ID = "11111111-1111-4111-8111-111111111111"
PRIVATE = [
    "secret-query-value",
    "secret-bearer-value",
    "secret-body-value",
    "private@example.invalid",
    "secret-token-value",
    "secret-internal-key",
    "secret-cookie-value",
    "secret-exception-value",
    "secret-user-agent",
    "203.0.113.23",
    "secret-user-id",
]


class MemoryMetricExporter(MetricExporter):
    def __init__(self):
        super().__init__()
        self.batches = []

    def export(self, metrics_data, timeout_millis=10000, **kwargs):
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def shutdown(self, timeout_millis=30000, **kwargs):
        pass

    def force_flush(self, timeout_millis=10000):
        return True


def memory_exporters():
    return {
        "traces": InMemorySpanExporter(),
        "metrics": MemoryMetricExporter(),
        "logs": InMemoryLogRecordExporter(),
    }


def metrics(exporters):
    return [
        metric
        for resource in exporters["metrics"].batches[-1].resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    ]


@pytest.fixture
def database_engine(monkeypatch):
    # Engine y dialecto reales; sólo se dobla la conexión DBAPI, sin red.
    connection = MagicMock()
    connection.notices = []
    connection.info.dbname = "social_test"
    cursor = connection.cursor.return_value
    cursor.connection = connection
    cursor.description = (("value", None, None, None, None, None, None),)
    cursor.rowcount = 1
    cursor.fetchone.return_value = (1,)

    def execute(statement, parameters):
        if "failed_query" in statement:
            raise ProgrammingError(PRIVATE[7])

    cursor.execute.side_effect = execute
    monkeypatch.setattr(PGDialect_psycopg2, "on_connect", lambda self: None)
    engine = create_engine(
        "postgresql+psycopg2://unused:unused@db.example.invalid/social_test",
        creator=lambda: connection,
    )
    monkeypatch.setattr(engine.dialect, "initialize", lambda conn: None)
    yield engine
    engine.dispose()


def database_query(engine, failed=False):
    with engine.connect() as connection:
        connection.execute(
            text("SELECT failed_query" if failed else "SELECT '" + PRIVATE[3] + "', :token"),
            {"token": PRIVATE[4]},
        )


@pytest.fixture
async def observed(monkeypatch, database_engine):
    # Aun con captura de headers externa, el exporter sólo recibe la allowlist.
    for variable in (
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST",
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_RESPONSE",
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_REQUEST",
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_CLIENT_RESPONSE",
    ):
        monkeypatch.setenv(variable, ".*")
    monkeypatch.setattr(auth, "INTERNAL_API_KEY", PRIVATE[5])
    wire = []

    async def transport(_self, request):
        wire.append(request)
        if request.url.host == "failed.example.invalid":
            raise httpx.ConnectError(PRIVATE[7])
        return httpx.Response(200, json={"sub": "user-1", "role": "USER", "sid": "session-1"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    app = FastAPI()
    exporters, output = memory_exporters(), io.StringIO()
    telemetry = initialize_telemetry(
        app, environ=ENV, exporters=exporters, stdout=output, engine=database_engine
    )

    @app.post("/internal/items/{item_id}", dependencies=[Depends(verify_internal_service)])
    def internal(item_id: str):
        database_query(database_engine)
        logging.getLogger("app.notification_dispatcher").warning(
            "notification-service rechazó el evento: status %s", PRIVATE[3]
        )
        return {"ok": True}

    @app.get("/profiles/{user_id}")
    def profile(user_id: str, user=Depends(get_current_user)):
        assert baggage.get_all() == {}
        database_query(database_engine)
        return {"ok": True}

    @app.get("/health")
    def health():
        database_query(database_engine)
        logging.getLogger("app.main").error(PRIVATE[7])
        return {"status": "ok"}

    @app.get("/failure")
    def failure():
        database_query(database_engine, failed=True)
        raise RuntimeError(PRIVATE[7])

    @app.get("/upstream-failure")
    async def upstream_failure():
        async with httpx.AsyncClient() as outgoing:
            await outgoing.get("https://failed.example.invalid/?email=" + PRIVATE[3])

    @app.post("/dispatch")
    async def dispatch():
        send = notification_dispatcher.http_sender(
            "http://notification.example.invalid", PRIVATE[5]
        )
        return {"sent": await send({"actorUsername": PRIVATE[3], "body": PRIVATE[2]})}

    @app.get("/status/{code}")
    def status(code: int):
        return JSONResponse({}, status_code=code)

    @app.get("/stream")
    async def stream():
        async def chunks():
            yield b"one"
            yield b"two"

        return StreamingResponse(chunks())

    try:
        yield app, telemetry, exporters, output, wire
    finally:
        await telemetry.shutdown()


@pytest.mark.parametrize("value", [None, "false", "TRUE", "1"])
def test_disabled_does_not_initialize_anything(monkeypatch, value):
    environ = {} if value is None else {"OTEL_ENABLED": value}
    constructor = MagicMock(side_effect=AssertionError("no SDKs"))
    monkeypatch.setattr(observability, "Telemetry", constructor)
    app = FastAPI()
    assert initialize_telemetry(app, environ=environ) is None
    assert TestClient(app).get("/not-found").status_code == 404
    constructor.assert_not_called()


@pytest.mark.parametrize(
    "endpoint",
    [
        "",
        "http://otlp.example.invalid/otlp",
        "https://fake:secret-value@otlp.example.invalid/otlp",
        "https://otlp.example.invalid/otlp?secret-value",
        "https://otlp.example.invalid/otlp#secret-value",
        "https://otlp.example.invalid/otlp?",
        "https://otlp.example.invalid/otlp#",
        "https://otlp.example.invalid:secret-value/otlp",
        "https://[invalid/secret-value",
        "https://otlp.example.invalid/secret-value\n",
        "https://otlp.example.invalid\\secret-value/otlp",
    ],
)
def test_invalid_endpoint_fails_without_values(endpoint):
    with pytest.raises(ValueError, match="endpoint HTTPS") as error:
        telemetry_config({**ENV, "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint})
    assert "secret-value" not in str(error.value)


@pytest.mark.parametrize(
    "authorization", ["", "Bearer secret-value", "Basic secret-value", "Basic"]
)
def test_invalid_authorization_fails_without_values(authorization):
    with pytest.raises(ValueError, match="Basic") as error:
        telemetry_config({**ENV, "OTEL_EXPORTER_OTLP_AUTHORIZATION": authorization})
    assert "secret-value" not in str(error.value)


@pytest.mark.parametrize("ratio", ["-0.1", "1.1", "nan", "inf", "secret-value", ""])
def test_invalid_ratio_fails_without_values(ratio):
    with pytest.raises(ValueError, match="muestreo") as error:
        telemetry_config({**ENV, "OTEL_TRACES_SAMPLER_ARG": ratio})
    assert "secret-value" not in str(error.value)


def test_config_defaults_and_trailing_slash():
    config = telemetry_config(
        {**ENV, "OTEL_EXPORTER_OTLP_ENDPOINT": ENV["OTEL_EXPORTER_OTLP_ENDPOINT"] + "/"}
    )
    assert config["endpoint"] == ENV["OTEL_EXPORTER_OTLP_ENDPOINT"]
    assert config["ratio"] == 1
    assert config["version"] == "unknown"
    assert config["environment"] == "production"


def incoming_headers(sampled="01"):
    return {
        "traceparent": f"00-{TRACE_ID}-{PARENT_ID}-{sampled}",
        "X-Request-Id": REQUEST_ID,
        "Authorization": "Bearer " + PRIVATE[1],
        "X-Internal-Api-Key": PRIVATE[5],
        "Cookie": "session=" + PRIVATE[6],
        "User-Agent": PRIVATE[8],
        "X-Forwarded-For": PRIVATE[9],
        "baggage": "email=" + PRIVATE[3],
    }


async def test_internal_trace_postgresql_metrics_and_log_contract(observed):
    app, telemetry, exporters, output, _wire = observed
    response = TestClient(app).post(
        "/internal/items/secret-user-id?email=" + PRIVATE[0],
        headers=incoming_headers(),
        json={"body": PRIVATE[2], "email": PRIVATE[3], "token": PRIVATE[4]},
    )
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == REQUEST_ID
    telemetry.flush()
    spans = exporters["traces"].get_finished_spans()
    server = next(span for span in spans if span.kind == trace.SpanKind.SERVER)
    database = next(span for span in spans if span.name == "postgresql.query")
    assert len(spans) == 3
    assert f"{server.context.trace_id:032x}" == TRACE_ID
    assert f"{server.parent.span_id:016x}" == PARENT_ID
    assert database.context.trace_id == server.context.trace_id
    assert database.parent.span_id == server.context.span_id
    assert server.name == "POST /internal/items/{item_id}"
    assert dict(server.attributes) == {
        "http.request.method": "POST",
        "http.route": "/internal/items/{item_id}",
        "http.response.status_code": 200,
    }
    assert dict(database.attributes) == {
        "db.system": "postgresql",
        "db.name": "social_test",
    }
    assert dict(server.resource.attributes) == {
        "service.name": "social-service",
        "service.version": "unknown",
        "deployment.environment.name": "production",
    }
    records = exporters["logs"].get_finished_logs()
    log = next(
        record.log_record
        for record in records
        if "HTTP request completed" in record.log_record.body
    )
    fields = json.loads(log.body)
    assert set(fields) == {
        "timestamp",
        "level",
        "service",
        "route",
        "method",
        "status",
        "duration_ms",
        "msg",
        "request_id",
        "trace_id",
        "span_id",
        "trace_sampled",
    }
    assert dict(log.attributes) == fields
    assert fields["trace_id"] == TRACE_ID
    assert fields["span_id"] == f"{server.context.span_id:016x}"
    assert fields["trace_sampled"] is True
    assert fields["request_id"] == REQUEST_ID
    assert log.trace_id == server.context.trace_id
    assert log.span_id == server.context.span_id
    application_log = records[0].log_record
    assert json.loads(application_log.body)["msg"] == (
        "notification-service rechazó el evento: status %s"
    )
    assert application_log.trace_id == server.context.trace_id
    assert application_log.span_id == server.context.span_id
    assert fields["timestamp"].endswith("Z")
    assert isinstance(fields["duration_ms"], int)
    assert fields in [json.loads(line) for line in output.getvalue().splitlines()]
    emitted = metrics(exporters)
    assert {metric.name for metric in emitted} == {
        "http.server.requests",
        "http.server.request.duration",
    }
    for metric in emitted:
        assert dict(metric.data.data_points[0].attributes) == dict(server.attributes)
        assert metric.data.aggregation_temporality.name == "CUMULATIVE"
        point = metric.data.data_points[0]
        if metric.name == "http.server.requests":
            assert metric.unit == ""
            assert type(metric.data).__name__ == "Sum"
            assert metric.data.is_monotonic is True
            assert point.value == 1
        else:
            assert metric.unit == "s"
            assert type(metric.data).__name__ == "Histogram"
            assert point.explicit_bounds == BUCKETS
            assert point.count == 1
            assert point.sum >= 0
    serialized = output.getvalue() + "".join(span.to_json() for span in spans)
    serialized += "".join(record.to_json() for record in records)
    serialized += exporters["metrics"].batches[-1].to_json()
    for private in PRIVATE:
        assert private not in serialized
    for forbidden in (
        "db.statement",
        "db.query.text",
        "http.url",
        "url.full",
        "exception.message",
        "exception.stacktrace",
        "x-internal-api-key",
        "authorization",
    ):
        assert forbidden not in serialized.lower()
    # Evidencia tomada de los exporters para revisar el contrato sin red.
    print(
        json.dumps(
            {
                "spans": [
                    {"name": span.name, "kind": span.kind.name, "attributes": dict(span.attributes)}
                    for span in spans
                ],
                "metrics": [
                    {
                        "name": metric.name,
                        "unit": metric.unit,
                        "type": type(metric.data).__name__,
                        "attributes": dict(metric.data.data_points[0].attributes),
                    }
                    for metric in emitted
                ],
                "log": fields,
            },
            ensure_ascii=False,
        )
    )


async def test_outgoing_identity_continues_trace_and_request_id_without_baggage(observed):
    app, telemetry, exporters, _output, wire = observed
    response = TestClient(app).get("/profiles/secret-user-id", headers=incoming_headers())
    assert response.status_code == 200
    telemetry.flush()
    spans = exporters["traces"].get_finished_spans()
    assert len(spans) == 4
    server = next(span for span in spans if span.kind == trace.SpanKind.SERVER)
    outgoing = next(
        span
        for span in spans
        if "http.request.method" in span.attributes and span.kind == trace.SpanKind.CLIENT
    )
    assert outgoing.name == "POST"
    assert outgoing.parent.span_id == server.context.span_id
    assert dict(outgoing.attributes) == {
        "http.request.method": "POST",
        "http.response.status_code": 200,
    }
    assert wire[0].headers["traceparent"] == f"00-{TRACE_ID}-{outgoing.context.span_id:016x}-01"
    assert wire[0].headers["X-Request-Id"] == REQUEST_ID
    assert "baggage" not in wire[0].headers
    assert PRIVATE[1] not in "".join(span.to_json() for span in spans)


async def test_outbox_sender_propagates_context_and_has_own_root_outside_request(observed):
    app, telemetry, exporters, output, wire = observed
    response = TestClient(app).post("/dispatch", headers=incoming_headers())
    assert response.json() == {"sent": True}
    # Es el sender real del outbox, ejecutado sin contexto HTTP activo.
    send = notification_dispatcher.http_sender("http://notification.example.invalid", PRIVATE[5])
    assert await send({"actorUsername": PRIVATE[3], "body": PRIVATE[2]}) is True
    telemetry.flush()
    spans = exporters["traces"].get_finished_spans()
    server = next(span for span in spans if span.kind == trace.SpanKind.SERVER)
    clients = [span for span in spans if span.kind == trace.SpanKind.CLIENT]
    assert len(clients) == 2
    assert clients[0].parent.span_id == server.context.span_id
    assert clients[1].parent is None
    assert clients[1].context.trace_id != server.context.trace_id
    for index, span in enumerate(clients):
        assert span.name == "POST"
        assert dict(span.attributes) == {
            "http.request.method": "POST",
            "http.response.status_code": 200,
        }
        request = wire[index]
        assert request.url.path == "/internal/events"
        assert request.headers["X-Internal-Api-Key"] == PRIVATE[5]
        assert request.headers["traceparent"] == (
            f"00-{span.context.trace_id:032x}-{span.context.span_id:016x}"
            f"-{int(span.context.trace_flags):02x}"
        )
        assert "baggage" not in request.headers
    assert wire[0].headers["X-Request-Id"] == REQUEST_ID
    assert UUID(wire[1].headers["X-Request-Id"])
    assert wire[1].headers["X-Request-Id"] != REQUEST_ID
    serialized = output.getvalue() + "".join(span.to_json() for span in spans)
    serialized += "".join(record.to_json() for record in exporters["logs"].get_finished_logs())
    serialized += exporters["metrics"].batches[-1].to_json()
    for private in PRIVATE:
        assert private not in serialized
    print(
        json.dumps(
            {
                "outgoing_spans": [
                    {"name": span.name, "kind": span.kind.name, "attributes": dict(span.attributes)}
                    for span in clients
                ]
            }
        )
    )


async def test_sql_comments_literals_and_parameters_never_reach_exporters(
    observed, database_engine
):
    _app, telemetry, exporters, output, _wire = observed
    with database_engine.connect() as connection:
        connection.execute(text("--" + PRIVATE[3] + "\nSELECT :token"), {"token": PRIVATE[4]})
    telemetry.flush()
    spans = exporters["traces"].get_finished_spans()
    assert {span.name for span in spans} == {"postgresql.connect", "postgresql.query"}
    serialized = "".join(span.to_json() for span in spans) + output.getvalue()
    assert PRIVATE[3] not in serialized
    assert PRIVATE[4] not in serialized
    assert "db.statement" not in serialized


@pytest.mark.parametrize("bad_id", ["not-a-uuid", "", "11111111-1111-4111-8111-11111111111Z"])
async def test_invalid_request_id_is_replaced(observed, bad_id):
    app, telemetry, exporters, _output, _wire = observed
    response = TestClient(app).get("/missing", headers={"X-Request-Id": bad_id})
    generated = response.headers["X-Request-Id"]
    assert str(UUID(generated)) == generated
    assert generated != bad_id
    telemetry.flush()
    log = json.loads(exporters["logs"].get_finished_logs()[-1].log_record.body)
    assert log["request_id"] == generated


async def test_unmatched_probes_method_and_stream_have_only_contract_metrics(observed):
    app, telemetry, exporters, output, _wire = observed
    client = TestClient(app)
    assert client.get("/health?token=" + PRIVATE[4]).status_code == 200
    telemetry.flush()
    assert not exporters["traces"].get_finished_spans()
    assert not exporters["metrics"].batches
    assert not exporters["logs"].get_finished_logs()
    assert output.getvalue() == ""
    assert client.get("/missing/secret-user-id").status_code == 404
    assert client.request("BREW", "/status/200").status_code == 405
    assert client.get("/stream").text == "onetwo"
    telemetry.flush()
    completions = [
        json.loads(record.log_record.body) for record in exporters["logs"].get_finished_logs()
    ]
    assert len(completions) == 3
    assert (completions[0]["route"], completions[0]["level"]) == ("unmatched", "warn")
    assert (completions[1]["method"], completions[1]["route"]) == ("_OTHER", "/status/{code}")
    assert completions[2]["status"] == 200
    for metric in metrics(exporters):
        for point in metric.data.data_points:
            assert set(point.attributes) == {
                "http.request.method",
                "http.route",
                "http.response.status_code",
            }
            assert point.attributes["http.route"] != "/health"


@pytest.mark.parametrize("path", ["/failure", "/upstream-failure", "/status/503"])
async def test_failures_only_export_status_without_exception_values(observed, path):
    app, telemetry, exporters, output, _wire = observed
    response = TestClient(app, raise_server_exceptions=False).get(path)
    assert response.status_code >= 500
    assert UUID(response.headers["X-Request-Id"])
    telemetry.flush()
    spans = exporters["traces"].get_finished_spans()
    assert spans
    for span in spans:
        expected = (
            trace.StatusCode.UNSET if span.name == "postgresql.connect" else trace.StatusCode.ERROR
        )
        assert span.status.status_code == expected
        assert span.status.description is None
        assert not span.events
    exported = "".join(record.to_json() for record in exporters["logs"].get_finished_logs())
    assert PRIVATE[7] not in output.getvalue() + exported
    assert PRIVATE[7] not in "".join(span.to_json() for span in spans)
    completed = [
        json.loads(record.log_record.body) for record in exporters["logs"].get_finished_logs()
    ]
    assert completed[-1]["level"] == "error"


async def test_unsampled_parent_still_correlates_logs_and_metrics(observed):
    app, telemetry, exporters, _output, wire = observed
    response = TestClient(app).get("/profiles/any", headers=incoming_headers("00"))
    assert response.status_code == 200
    telemetry.flush()
    assert not exporters["traces"].get_finished_spans()
    log = json.loads(exporters["logs"].get_finished_logs()[-1].log_record.body)
    assert log["trace_id"] == TRACE_ID
    assert log["trace_sampled"] is False
    assert wire[0].headers["traceparent"].endswith("-00")
    assert len(metrics(exporters)) == 2


async def test_lifespan_closes_telemetry_after_outbox(monkeypatch):
    calls = []
    telemetry = MagicMock()

    async def shutdown():
        calls.append("shutdown")

    async def run(*args):
        calls.append("outbox")
        try:
            await asyncio.Event().wait()
        finally:
            calls.append("cancelled")

    telemetry.shutdown = shutdown
    monkeypatch.setattr(
        main, "initialize_telemetry", lambda app: calls.append("telemetry") or telemetry
    )
    monkeypatch.setattr(main, "NOTIFICATION_SERVICE_URL", "http://notification.example.invalid")
    monkeypatch.setattr(main.auth, "INTERNAL_API_KEY", PRIVATE[5])
    monkeypatch.setattr(main.notification_dispatcher, "run_forever", run)
    async with main.lifespan(main.app):
        await asyncio.sleep(0)
    assert calls == ["telemetry", "outbox", "cancelled", "shutdown"]


async def test_otlp_configuration_queues_and_resource(monkeypatch):
    from opentelemetry.exporter.otlp.proto.http import (
        _log_exporter,
        metric_exporter,
        trace_exporter,
    )
    from opentelemetry.sdk._logs import export as log_export
    from opentelemetry.sdk.trace import export as span_export

    batches = []
    for module, name in (
        (span_export, "BatchSpanProcessor"),
        (log_export, "BatchLogRecordProcessor"),
    ):
        constructor = MagicMock(wraps=getattr(module, name))
        monkeypatch.setattr(module, name, constructor)
        batches.append(constructor)

    exporters = memory_exporters()
    constructors = []
    for module, name, signal in (
        (trace_exporter, "OTLPSpanExporter", "traces"),
        (metric_exporter, "OTLPMetricExporter", "metrics"),
        (_log_exporter, "OTLPLogExporter", "logs"),
    ):
        constructor = MagicMock(return_value=exporters[signal])
        monkeypatch.setattr(module, name, constructor)
        constructors.append((signal, constructor))
    app = FastAPI()
    telemetry = initialize_telemetry(
        app,
        environ={**ENV, "APP_VERSION": "fake-sha", "OTEL_DEPLOYMENT_ENVIRONMENT": "test"},
        stdout=io.StringIO(),
    )
    try:
        for constructor in batches:
            assert constructor.call_args.kwargs == {
                "max_queue_size": 512,
                "max_export_batch_size": 64,
                "schedule_delay_millis": 1000,
                "export_timeout_millis": 3000,
            }
        for signal, constructor in constructors:
            options = constructor.call_args.kwargs
            assert options["endpoint"] == ENV["OTEL_EXPORTER_OTLP_ENDPOINT"] + "/v1/" + signal
            assert options["headers"] == {"Authorization": ENV["OTEL_EXPORTER_OTLP_AUTHORIZATION"]}
            assert options["timeout"] == 3
        assert telemetry.metric_reader._export_interval_millis == 60000
        assert telemetry.metric_reader._export_timeout_millis == 3000
        assert dict(telemetry.traces.resource.attributes) == {
            "service.name": "social-service",
            "service.version": "fake-sha",
            "deployment.environment.name": "test",
        }
    finally:
        await telemetry.shutdown()


async def test_sdk_shutdown_has_total_deadline_and_restores_state(observed, monkeypatch):
    _app, telemetry, _exporters, _output, _wire = observed
    release = threading.Event()
    originals = [
        provider.shutdown for provider in (telemetry.traces, telemetry.metrics, telemetry.logs)
    ]
    for provider in (telemetry.traces, telemetry.metrics, telemetry.logs):
        monkeypatch.setattr(provider, "shutdown", lambda: release.wait(10))
    previous = telemetry.previous_propagator
    started = perf_counter()
    try:
        await telemetry.shutdown()
        assert 4.8 <= perf_counter() - started < 5.5
        assert propagate.get_global_textmap() is previous
    finally:
        release.set()
        await asyncio.gather(*telemetry.shutdown_done)
        for provider, original in zip(
            (telemetry.traces, telemetry.metrics, telemetry.logs), originals, strict=True
        ):
            monkeypatch.setattr(provider, "shutdown", original)
            original()


async def test_logs_are_sanitized_on_stdout_and_otlp(observed):
    _app, telemetry, exporters, output, _wire = observed
    template = "Una plantilla nueva: %s"

    class DatabaseError(Exception):
        pgcode = "28P01"

    try:
        try:
            raise DatabaseError(PRIVATE[3])
        except DatabaseError as error:
            raise RuntimeError(PRIVATE[7]) from error
    except RuntimeError:
        logging.getLogger("app.notification_dispatcher").exception(
            template, PRIVATE[4], extra={"email": PRIVATE[3]}
        )
    logging.getLogger("uvicorn.access").info(PRIVATE[3])
    logging.getLogger("httpx").info(PRIVATE[3])
    try:
        raise ConnectionRefusedError(errno.ECONNREFUSED, PRIVATE[10])
    except ConnectionRefusedError:
        logging.getLogger("sqlalchemy.pool").warning("Pool: %s", PRIVATE[10], exc_info=True)
    logging.getLogger("app.main").info({"value": PRIVATE[0]})
    logging.getLogger("uvicorn.error").error(
        "Traceback (most recent call last):\nRuntimeError: " + PRIVATE[2]
    )
    logging.getLogger("opentelemetry.sdk").error("Exporter: %s", PRIVATE[6])
    telemetry.flush()
    records = [json.loads(line) for line in output.getvalue().splitlines()]
    exported = [
        json.loads(record.log_record.body) for record in exporters["logs"].get_finished_logs()
    ]
    # Mismo registro saneado en ambos destinos; el log del SDK sólo va a stdout.
    assert records[:-1] == exported
    assert [(record["logger"], record["msg"]) for record in records] == [
        ("app.notification_dispatcher", template),
        ("sqlalchemy.pool", "Library log"),
        ("app.main", "Application log"),
        ("uvicorn.error", "ASGI server log"),
        ("opentelemetry.sdk", "Library log"),
    ]
    assert [record["level"] for record in exported] == ["error", "warn", "info", "error"]
    assert records[0]["error_type"].startswith("RuntimeError > ")
    assert records[0]["error_type"].endswith(".<locals>.DatabaseError")
    assert records[0]["error_code"] == "28P01"
    assert records[1]["error_type"] == "ConnectionRefusedError"
    assert records[1]["error_code"] == "ECONNREFUSED"
    allowed = {"timestamp", "level", "service", "msg", "logger", "error_type", "error_code"}
    assert all(set(record) <= allowed for record in records)
    for private in PRIVATE:
        assert private not in output.getvalue()
        assert private not in json.dumps(exported)


async def test_slow_and_failing_exporters_do_not_block_business_requests(observed, monkeypatch):
    app, telemetry, exporters, _output, _wire = observed
    blocked, release = threading.Event(), threading.Event()

    def slow_export(*args, **kwargs):
        blocked.set()
        release.wait(10)
        raise RuntimeError(PRIVATE[7])

    monkeypatch.setattr(exporters["traces"], "export", slow_export)
    monkeypatch.setattr(exporters["logs"], "export", slow_export)
    client = TestClient(app)
    try:
        assert client.get("/status/200").status_code == 200
        assert await asyncio.to_thread(blocked.wait, 2)
        started = perf_counter()
        for _ in range(5):
            assert client.get("/status/202").status_code == 202
        assert perf_counter() - started < 1
    finally:
        release.set()


@pytest.mark.parametrize("sampled,span_count", [("01", 1), ("00", 0), (None, 0)])
async def test_ratio_zero_only_samples_when_parent_is_sampled(sampled, span_count):
    app = FastAPI()

    @app.get("/resource")
    def resource():
        return {}

    exporters = memory_exporters()
    telemetry = initialize_telemetry(
        app,
        environ={**ENV, "OTEL_TRACES_SAMPLER_ARG": "0"},
        exporters=exporters,
        stdout=io.StringIO(),
    )
    try:
        headers = incoming_headers(sampled) if sampled is not None else {}
        assert TestClient(app).get("/resource", headers=headers).status_code == 200
        telemetry.flush()
        assert len(exporters["traces"].get_finished_spans()) == span_count
    finally:
        await telemetry.shutdown()


async def test_real_app_lifespan_and_parameterized_route(monkeypatch):
    exporters, output = memory_exporters(), io.StringIO()
    monkeypatch.setattr(main, "NOTIFICATION_SERVICE_URL", "")
    monkeypatch.setattr(
        main,
        "initialize_telemetry",
        lambda app: initialize_telemetry(app, environ=ENV, exporters=exporters, stdout=output),
    )
    try:
        with TestClient(main.app) as client:
            response = client.delete("/follows/secret-user-id")
            assert response.status_code == 401
            assert UUID(response.headers["X-Request-Id"])
        spans = exporters["traces"].get_finished_spans()
        assert len(spans) == 1
        assert spans[0].name == "DELETE /follows/{user_id}"
        assert dict(spans[0].attributes) == {
            "http.request.method": "DELETE",
            "http.route": "/follows/{user_id}",
            "http.response.status_code": 401,
        }
    finally:
        main.app.dependency_overrides.clear()
