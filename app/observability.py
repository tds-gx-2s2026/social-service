"""Configuración y ciclo de vida de las tres señales del contrato ADR 0009."""

import asyncio
import errno
import json
import logging
import math
import os
import re
import sys
import threading
from contextvars import ContextVar
from datetime import UTC, datetime
from time import perf_counter
from urllib.parse import urlsplit
from uuid import UUID, uuid4

SERVICE = "social-service"
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
SAFE_CODE = re.compile(r"[A-Z0-9_]{1,32}")
request_id = ContextVar("request_id", default=None)
probe = ContextVar("probe", default=False)


def telemetry_config(environ):
    if environ.get("OTEL_ENABLED") != "true":
        return None
    endpoint = environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    try:
        url = urlsplit(endpoint)
        valid = (
            url.scheme == "https"
            and url.hostname
            and url.port != 0
            and not url.username
            and not url.password
            and "@" not in url.netloc
            and "?" not in endpoint
            and "#" not in endpoint
            and not re.search(r"[\s\\]", endpoint)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("OTLP requiere un endpoint HTTPS sin credenciales, query ni fragmento")
    authorization = environ.get("OTEL_EXPORTER_OTLP_AUTHORIZATION", "")
    if not re.fullmatch(r"Basic [A-Za-z0-9+/]+=*", authorization):
        raise ValueError("OTLP requiere autorización Basic válida")
    try:
        ratio = float(environ.get("OTEL_TRACES_SAMPLER_ARG", "1"))
    except ValueError:
        ratio = math.nan
    if not math.isfinite(ratio) or not 0 <= ratio <= 1:
        raise ValueError("Ratio de muestreo OTLP inválido")
    return {
        "endpoint": endpoint.rstrip("/"),
        "authorization": authorization,
        "ratio": ratio,
        "environment": environ.get("OTEL_DEPLOYMENT_ENVIRONMENT", "production"),
        "version": environ.get("APP_VERSION", "unknown"),
    }


def initialize_telemetry(app, *, environ=None, exporters=None, stdout=None, engine=None):
    config = telemetry_config(os.environ if environ is None else environ)
    if config is None:
        return None
    # Los SDKs y sus workers sólo se cargan cuando la telemetría está habilitada.
    return Telemetry(app, config, exporters, stdout, engine)


class Telemetry:
    def __init__(self, app, config, exporters, stdout, engine):
        from opentelemetry import propagate
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
        from opentelemetry.metrics import NoOpMeterProvider
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        resource = Resource(
            {
                "service.name": SERVICE,
                "service.version": config["version"],
                "deployment.environment.name": config["environment"],
            }
        )
        self.stdout = stdout if stdout is not None else sys.stdout
        self.closed = False
        self.output_lock = threading.Lock()
        self.previous_propagator = propagate.get_global_textmap()
        propagate.set_global_textmap(TraceContextTextMapPropagator())
        self.no_metrics = NoOpMeterProvider()

        def exporter(signal, factory):
            if exporters is not None:
                return exporters[signal]
            return factory(
                endpoint=f"{config['endpoint']}/v1/{signal}",
                headers={"Authorization": config["authorization"]},
                timeout=3,
                meter_provider=self.no_metrics,
            )

        queue = dict(
            max_queue_size=512,
            max_export_batch_size=64,
            schedule_delay_millis=1000,
            export_timeout_millis=3000,
        )
        self.traces = TracerProvider(
            resource=resource,
            sampler=ParentBased(TraceIdRatioBased(config["ratio"])),
            shutdown_on_exit=False,
        )
        self.traces.add_span_processor(
            safe_span_processor(BatchSpanProcessor(exporter("traces", OTLPSpanExporter), **queue))
        )
        self.metric_reader = PeriodicExportingMetricReader(
            exporter("metrics", OTLPMetricExporter),
            export_interval_millis=60000,
            export_timeout_millis=3000,
        )
        self.metrics = MeterProvider(
            resource=resource,
            metric_readers=[self.metric_reader],
            views=[
                View(
                    instrument_name="http.server.request.duration",
                    aggregation=ExplicitBucketHistogramAggregation(BUCKETS),
                )
            ],
            shutdown_on_exit=False,
        )
        meter = self.metrics.get_meter("udesa-x.social")
        self.requests = meter.create_counter("http.server.requests")
        self.duration = meter.create_histogram("http.server.request.duration", unit="s")
        self.logs = LoggerProvider(
            resource=resource, shutdown_on_exit=False, meter_provider=self.no_metrics
        )
        self.logs.add_log_record_processor(
            BatchLogRecordProcessor(exporter("logs", OTLPLogExporter), **queue)
        )
        self.logger = self.logs.get_logger("udesa-x.social")
        self.httpx = HTTPXClientInstrumentor()
        self.httpx.instrument(
            tracer_provider=self.traces,
            meter_provider=self.no_metrics,
            request_hook=self.outgoing_request,
            async_request_hook=self.outgoing_async_request,
        )
        if engine is None:
            from app.database import engine

        self.database = SQLAlchemyInstrumentor()
        # La allowlist descarta SQL, parámetros y excepciones antes de encolar.
        self.database.instrument(
            engine=engine,
            tracer_provider=self.traces,
            meter_provider=self.no_metrics,
            enable_commenter=False,
        )
        self.app = app
        self.original_stack = app.middleware_stack or app.build_middleware_stack()
        app.middleware_stack = RequestTelemetry(self.original_stack, app, self)
        self.install_logging()

    def outgoing_request(self, _span, request):
        # Fuera de un request (outbox), cada llamada tiene un id propio.
        request.headers["X-Request-Id"] = request_id.get() or str(uuid4())

    async def outgoing_async_request(self, span, request):
        self.outgoing_request(span, request)

    def emit(self, fields, span=None, export=True):
        from opentelemetry import trace
        from opentelemetry._logs import SeverityNumber

        span = span or trace.get_current_span()
        sc = span.get_span_context()
        record = {
            "timestamp": datetime.now(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": "info",
            "service": SERVICE,
            **fields,
        }
        if sc.is_valid:
            record.update(trace_id=f"{sc.trace_id:032x}", span_id=f"{sc.span_id:016x}")
        payload = json.dumps(record, ensure_ascii=False)
        try:
            with self.output_lock:
                self.stdout.write(payload + "\n")
                self.stdout.flush()
        except OSError:
            pass
        if not export:
            return
        self.logger.emit(
            body=payload,
            attributes=record,
            context=trace.set_span_in_context(span),
            severity_number={
                "info": SeverityNumber.INFO,
                "warn": SeverityNumber.WARN,
                "error": SeverityNumber.ERROR,
            }[record["level"]],
            severity_text=record["level"],
        )

    def install_logging(self):
        self.handler = JsonHandler(self)
        root = logging.getLogger()
        self.previous_logging = (root.handlers[:], root.level)
        root.handlers = [self.handler]
        root.setLevel(logging.INFO)
        self.previous_uvicorn = {}
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            logger = logging.getLogger(name)
            self.previous_uvicorn[name] = (logger.handlers[:], logger.propagate)
            logger.handlers = []
            logger.propagate = True

    def flush(self):
        self.traces.force_flush(timeout_millis=3000)
        self.metrics.force_flush(timeout_millis=3000)
        self.logs.force_flush(timeout_millis=3000)

    async def shutdown(self):
        from opentelemetry import propagate

        if self.closed:
            return
        deadline = perf_counter() + 5
        self.closed = True
        self.app.middleware_stack = self.original_stack
        self.httpx.uninstrument()
        self.database.uninstrument()
        propagate.set_global_textmap(self.previous_propagator)

        # Threads daemon: un exporter atascado no prolonga la salida del proceso.
        loop = asyncio.get_running_loop()
        done = [loop.create_future() for _ in range(3)]
        self.shutdown_done = done
        remaining = 3
        closing_lock = threading.Lock()

        def close(provider, finished):
            nonlocal remaining
            try:
                provider.shutdown()
            except Exception:
                pass
            finally:
                # Mantener el filtro mientras algún SDK todavía pueda loguear errores.
                with closing_lock:
                    remaining -= 1
                    if remaining == 0:
                        root = logging.getLogger()
                        root.handlers, level = self.previous_logging
                        root.setLevel(level)
                        for name, (handlers, propagate_logs) in self.previous_uvicorn.items():
                            logger = logging.getLogger(name)
                            logger.handlers, logger.propagate = handlers, propagate_logs
                try:
                    loop.call_soon_threadsafe(finished.set_result, None)
                except RuntimeError:
                    pass

        for provider, finished in zip((self.traces, self.metrics, self.logs), done, strict=True):
            threading.Thread(target=close, args=(provider, finished), daemon=True).start()
        await asyncio.wait(done, timeout=max(0, deadline - perf_counter()))


def safe_span_processor(delegate):
    from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor
    from opentelemetry.trace import Status

    class SafeSpanProcessor(SpanProcessor):
        def on_end(self, span):
            original = span.attributes or {}
            attributes = {}
            for current, legacy in (
                ("http.request.method", "http.method"),
                ("http.response.status_code", "http.status_code"),
            ):
                if (value := original.get(current, original.get(legacy))) is not None:
                    attributes[current] = value
            if "http.request.method" in attributes:
                method = attributes["http.request.method"]
                attributes["http.request.method"] = method if method in METHODS else "_OTHER"
            for key in ("http.route", "db.system", "db.name"):
                if key in original:
                    attributes[key] = original[key]
            name = span.name
            if span.instrumentation_scope.name == "opentelemetry.instrumentation.sqlalchemy":
                # El nombre original puede derivarse de SQL con comentarios o literales.
                name = "postgresql.connect" if name == "connect" else "postgresql.query"
            # Sin eventos, links ni descripción: pueden contener excepciones o valores.
            delegate.on_end(
                ReadableSpan(
                    name=name,
                    context=span.context,
                    parent=span.parent,
                    resource=span.resource,
                    attributes=attributes,
                    kind=span.kind,
                    status=Status(span.status.status_code),
                    start_time=span.start_time,
                    end_time=span.end_time,
                    instrumentation_scope=span.instrumentation_scope,
                )
            )

        def force_flush(self, timeout_millis=3000):
            return delegate.force_flush(timeout_millis)

        def shutdown(self):
            delegate.shutdown()

    return SafeSpanProcessor()


def error_fields(error):
    """Tipos y código seguro de la excepción, sin su mensaje: el texto puede traer valores."""
    types, code, seen = [], None, set()
    while error is not None and len(types) < 5 and id(error) not in seen:
        seen.add(id(error))
        kind = type(error)
        module = "" if kind.__module__ == "builtins" else f"{kind.__module__}."
        types.append(module + kind.__qualname__)
        code = code or safe_code(error)
        error = error.__cause__ or error.__context__
    return {"error_type": " > ".join(types), **({"error_code": code} if code else {})}


def safe_code(error):
    # SQLState de PostgreSQL, código de MongoDB o de FCM, errno del sistema.
    for name in ("pgcode", "sqlstate", "code", "errno"):
        value = getattr(error, name, None)
        if name == "errno" and isinstance(value, int):
            return errno.errorcode.get(value, str(value))
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        if isinstance(value, str) and SAFE_CODE.fullmatch(value):
            return value
    return None


class JsonHandler(logging.Handler):
    def __init__(self, telemetry):
        super().__init__()
        self.telemetry = telemetry

    def emit(self, record):
        # El acceso de uvicorn traía IP y query; lo reemplaza el registro de finalización.
        if probe.get() or record.name == "uvicorn.access":
            return
        app_log = record.name.startswith("app.")
        server_log = record.name.startswith("uvicorn")
        if not (app_log or server_log) and record.levelno < logging.WARNING:
            return
        level = "error" if record.levelno >= 40 else "warn" if record.levelno >= 30 else "info"
        # stdout y OTLP reciben el mismo registro: la plantilla tal cual (los logs usan %s,
        # nunca f-strings), nunca los args ni el texto de la excepción.
        if app_log:
            template = record.msg if isinstance(record.msg, str) else "Application log"
        elif server_log:
            # Uvicorn puede entregar un traceback ya formateado como record.msg.
            template = "ASGI server log"
        else:
            template = "Library log"
        fields = {"level": level, "msg": template, "logger": record.name}
        if record.exc_info and record.exc_info[1] is not None:
            fields.update(error_fields(record.exc_info[1]))
        # Los errores del propio SDK no vuelven a encolarse en OTLP.
        self.telemetry.emit(fields, export=not record.name.startswith("opentelemetry"))


class RequestTelemetry:
    def __init__(self, inner, app, telemetry):
        from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware

        self.inner, self.app, self.telemetry = inner, app, telemetry
        self.instrumented = OpenTelemetryMiddleware(
            self.request,
            tracer_provider=telemetry.traces,
            meter_provider=telemetry.no_metrics,
            default_span_details=self.span_details,
            server_request_hook=lambda span, scope: scope.update(telemetry_span=span),
            exclude_spans=["receive", "send"],
            http_capture_headers_server_request=[],
            http_capture_headers_server_response=[],
            http_capture_headers_sanitize_fields=[".*"],
        )

    def span_details(self, scope):
        from starlette.routing import Match

        route = "unmatched"
        for candidate in self.app.routes:
            match, _ = candidate.matches(scope)
            if match != Match.NONE:
                route = candidate.path
                if match == Match.FULL:
                    break
        method = scope["method"] if scope["method"] in METHODS else "_OTHER"
        scope["telemetry_attributes"] = {"http.request.method": method, "http.route": route}
        return f"{method} {route}", scope["telemetry_attributes"]

    async def __call__(self, scope, receive, send):
        from opentelemetry.instrumentation.utils import suppress_instrumentation

        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        if scope["path"] == "/health":
            token = probe.set(True)
            try:
                with suppress_instrumentation():
                    return await self.inner(scope, receive, send)
            finally:
                probe.reset(token)
        return await self.instrumented(scope, receive, send)

    async def request(self, scope, receive, send):
        from opentelemetry.trace import Status, StatusCode

        incoming = dict(scope["headers"]).get(b"x-request-id", b"")
        try:
            value = incoming.decode("ascii")
            UUID(value)
        except (ValueError, UnicodeError):
            value = str(uuid4())
        token = request_id.set(value)
        started, status, completed = perf_counter(), 499, False
        span = scope["telemetry_span"]

        def finish():
            nonlocal completed
            if completed:
                return
            completed = True
            elapsed = max(perf_counter() - started, 0)
            attributes = {**scope["telemetry_attributes"], "http.response.status_code": status}
            if span.is_recording():
                span.set_attribute("http.response.status_code", status)
                if status >= 500:
                    span.set_status(Status(StatusCode.ERROR))
            self.telemetry.requests.add(1, attributes)
            self.telemetry.duration.record(elapsed, attributes)
            sc = span.get_span_context()
            self.telemetry.emit(
                {
                    "level": "error" if status >= 500 else "warn" if status >= 400 else "info",
                    "route": attributes["http.route"],
                    "method": attributes["http.request.method"],
                    "status": status,
                    "duration_ms": round(elapsed * 1000),
                    "msg": "HTTP request completed",
                    "request_id": value,
                    "trace_id": f"{sc.trace_id:032x}",
                    "span_id": f"{sc.span_id:016x}",
                    "trace_sampled": bool(sc.trace_flags.sampled),
                },
                span,
            )

        async def response(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"
                ]
                message["headers"] = [*headers, (b"x-request-id", value.encode("ascii"))]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finish()

        try:
            await self.inner(scope, receive, response)
        except Exception:
            if not completed:
                status = 500
            raise
        finally:
            finish()
            request_id.reset(token)
