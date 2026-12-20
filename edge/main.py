"""Layanan ETA edge (satu aplikasi untuk Halte A dan Halte B).

Perbedaan antar halte sepenuhnya berasal dari konfigurasi:

    STOP_ID=halte-a          # halte yang dilayani instance ini
    ROUTES_FILE=routes.json  # berkas rute (di klaster: dari ConfigMap)
    APP_VERSION=1.0.0        # versi aplikasi (dipakai eksperimen rolling update)
    DWELL_TIME_S=0           # tambahan waktu tunggu (v2)
    NODE_NAME=...            # identitas node pemroses (biasanya dari Downward API)

Jalankan: python edge/main.py
"""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import (
    http_exception_handler as fastapi_http_exception_handler,
)
from fastapi.exception_handlers import (
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from eta import (
    DEFAULT_STALE_AFTER_S,
    TelemetryStore,
    build_eta,
    build_stop_relevance,
    now_ms,
)

DASHBOARD = Path(__file__).parent / "dashboard.html"

# FastAPI uses this detail when request-body decoding fails.
BODY_PARSE_ERROR_DETAIL = "There was an error parsing the body"


# --------------------------------------------------------------------------- #
# Konfigurasi
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Settings:
    stop_id: str
    stop_name: str
    stop_distance_m: float
    route_id: str
    route_length_m: float
    version: str
    node: str
    stale_after_s: float
    dwell_time_s: float
    host: str = "0.0.0.0"
    port: int = 8101
    route_stops: tuple[tuple[str, str, float], ...] = ()


def load_settings(routes_file: str | None = None) -> Settings:
    """Baca rute dari JSON lalu ambil halte sesuai ``STOP_ID``."""
    path = Path(routes_file or os.getenv("ROUTES_FILE", "simulator/routes.json"))
    route = json.loads(path.read_text(encoding="utf-8"))
    stop_id = os.getenv("STOP_ID", "halte-a")
    stop = next((item for item in route["stops"] if item["stop_id"] == stop_id), None)
    if stop is None:
        raise ValueError(f"halte '{stop_id}' tidak ada pada {path}")
    route_length_m = float(route["length_m"])
    stop_distance_m = float(stop["distance_m"])
    if not math.isfinite(route_length_m) or route_length_m <= 0 or not 0 <= stop_distance_m <= route_length_m:
        raise ValueError(f"panjang rute atau posisi halte tidak valid: {path}")

    return Settings(
        stop_id=stop_id,
        stop_name=stop["name"],
        stop_distance_m=stop_distance_m,
        route_id=route["route_id"],
        route_length_m=route_length_m,
        route_stops=tuple(
            (item["stop_id"], item["name"], float(item["distance_m"]))
            for item in sorted(route["stops"], key=lambda stop: float(stop["distance_m"]))
        ),
        version=os.getenv("APP_VERSION", "1.0.0"),
        node=os.getenv("NODE_NAME") or socket.gethostname(),
        stale_after_s=float(os.getenv("STALE_AFTER_S", DEFAULT_STALE_AFTER_S)),
        dwell_time_s=float(os.getenv("DWELL_TIME_S", "0")),
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8101")),
    )


# --------------------------------------------------------------------------- #
# Kontrak HTTP
# --------------------------------------------------------------------------- #
class Telemetry(BaseModel):
    """Satu sampel telemetri GPS dari simulator."""

    model_config = ConfigDict(extra="forbid")

    bus_id: str = Field(min_length=1, max_length=64)
    trip_id: str = Field(min_length=1, max_length=64)
    route_id: str = Field(min_length=1, max_length=64)
    seq: int = Field(ge=0)
    ts_ms: int = Field(gt=0)
    progress_m: float = Field(ge=0)
    speed_kmh: float = Field(ge=0, le=200)
    status: str = "running"


class TelemetryAck(BaseModel):
    accepted: bool
    status: str
    stop_id: str
    received_at_ms: int


class TelemetryMetrics:
    """Penghitung request telemetry process-local dengan snapshot thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {
            "requests_received": 0,
            "response_starts_observed": 0,
            "processing_in_flight": 0,
            "processing_aborted": 0,
            "accepted": 0,
            "rejected": 0,
            "duplicate_or_out_of_order": 0,
            "route_or_timestamp_validation_failures": 0,
            "schema_validation_failures": 0,
            "other_failures": 0,
            "request_parsing_failures": 0,
        }
        self._duration_count = 0
        self._duration_total_ms = 0.0
        self._duration_max_ms = 0.0

    def begin(self) -> None:
        with self._lock:
            self._counts["requests_received"] += 1
            self._counts["processing_in_flight"] += 1

    def finish(
        self,
        status_code: int | None,
        duration_ms: float,
        failure_category: str | None = None,
    ) -> None:
        with self._lock:
            self._counts["processing_in_flight"] -= 1
            self._duration_count += 1
            self._duration_total_ms += duration_ms
            self._duration_max_ms = max(self._duration_max_ms, duration_ms)
            if status_code is None:
                self._counts["processing_aborted"] += 1
                return

            self._counts["response_starts_observed"] += 1
            if status_code == HTTPStatus.ACCEPTED:
                self._counts["accepted"] += 1
                return

            self._counts["rejected"] += 1
            if failure_category is not None:
                self._counts[failure_category] += 1
            else:
                self._counts["other_failures"] += 1

    def snapshot(self) -> dict:
        with self._lock:
            counts = dict(self._counts)
            duration_count = self._duration_count
            duration_total_ms = self._duration_total_ms
            duration_max_ms = self._duration_max_ms
        return {
            **counts,
            "application_processing_ms": {
                "count": duration_count,
                "total": round(duration_total_ms, 3),
                "average": round(duration_total_ms / duration_count, 3)
                if duration_count
                else 0.0,
                "max": round(duration_max_ms, 3),
            },
        }


# --------------------------------------------------------------------------- #
# Aplikasi
# --------------------------------------------------------------------------- #
def create_app(settings: Settings | None = None) -> FastAPI:
    """Bangun aplikasi FastAPI. ``settings`` dapat diinjeksi saat pengujian."""
    cfg = settings or load_settings()
    store = TelemetryStore(route_id=cfg.route_id)
    started_at = time.time()
    metrics = TelemetryMetrics()
    route_stops = cfg.route_stops or (
        (cfg.stop_id, cfg.stop_name, cfg.stop_distance_m),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        print(f"[edge] siap stop={cfg.stop_id} versi={cfg.version} node={cfg.node} port={cfg.port}")
        yield
        print(f"[edge] berhenti stop={cfg.stop_id}")

    app = FastAPI(
        title=f"Smart Bus Stop - {cfg.stop_name}",
        version=cfg.version,
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.telemetry_metrics = metrics
    app.state.store = store

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        request: Request, exc: RequestValidationError
    ) -> Response:
        if request.method == "POST" and request.url.path == "/telemetry":
            category = "schema_validation_failures"
            if any(error.get("type") == "json_invalid" for error in exc.errors()):
                category = "request_parsing_failures"
            request.state.telemetry_failure_category = category
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        if (
            request.method == "POST"
            and request.url.path == "/telemetry"
            and exc.status_code == HTTPStatus.BAD_REQUEST
            and exc.detail == BODY_PARSE_ERROR_DETAIL
        ):
            request.state.telemetry_failure_category = "request_parsing_failures"
        return await fastapi_http_exception_handler(request, exc)

    def uptime_s() -> float:
        return round(time.time() - started_at, 1)

    @app.middleware("http")
    async def identity_headers(request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Stop"] = cfg.stop_id
        response.headers["X-Version"] = cfg.version
        response.headers["X-Node"] = cfg.node
        return response

    @app.middleware("http")
    async def observe_telemetry(request: Request, call_next):
        if request.method != "POST" or request.url.path != "/telemetry":
            return await call_next(request)
        started = time.perf_counter()
        metrics.begin()
        status_code = None
        try:
            response: Response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            failure_category = getattr(
                request.state, "telemetry_failure_category", None
            )
            metrics.finish(status_code, duration_ms, failure_category)

    @app.post("/telemetry", response_model=TelemetryAck, status_code=202)
    def ingest(
        telemetry: Telemetry, response: Response, request: Request
    ) -> TelemetryAck:
        if telemetry.route_id == cfg.route_id and not 0 <= telemetry.progress_m <= cfg.route_length_m:
            request.state.telemetry_failure_category = "route_or_timestamp_validation_failures"
            raise HTTPException(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                detail={
                    "code": "invalid_route_progress",
                    "message": "progress_m tidak boleh melebihi panjang rute",
                },
            )
        status, detail = store.ingest(telemetry.model_dump())
        if status in ("route_mismatch", "future_timestamp"):
            request.state.telemetry_failure_category = (
                "route_or_timestamp_validation_failures"
            )
            raise HTTPException(status_code=400, detail={"code": status, "message": detail})
        if status in ("duplicate", "out_of_order"):
            request.state.telemetry_failure_category = "duplicate_or_out_of_order"
            response.status_code = 409
        return TelemetryAck(
            accepted=status == "accepted",
            status=status,
            stop_id=cfg.stop_id,
            received_at_ms=now_ms(),
        )

    @app.get("/eta")
    def eta() -> dict:
        current = now_ms()
        payload = build_eta(
            store.latest(),
            cfg.stop_distance_m,
            current,
            stale_after_s=cfg.stale_after_s,
            dwell_time_s=cfg.dwell_time_s,
        )
        return {
            "stop_id": cfg.stop_id,
            "stop_name": cfg.stop_name,
            "generated_at_ms": current,
            "version": cfg.version,
            "node": cfg.node,
            "stale_after_s": cfg.stale_after_s,
            "dwell_time_s": cfg.dwell_time_s,
            **payload,
        }

    @app.get("/vehicles")
    def vehicles() -> dict:
        """Telemetri terakhir per bus — dipakai dasbor operator."""
        return {"stop_id": cfg.stop_id, "generated_at_ms": now_ms(), "vehicles": store.snapshots()}


    @app.get("/stop-relevance")
    def stop_relevance() -> dict:
        current = now_ms()
        return {
            "route_id": cfg.route_id,
            "generated_at_ms": current,
            "buses": build_stop_relevance(
                store.latest(),
                route_stops,
                current,
                stale_after_s=cfg.stale_after_s,
            ),
        }

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "stop_id": cfg.stop_id, "version": cfg.version, "node": cfg.node}

    @app.get("/ready")
    def ready() -> dict:
        return {"ready": True, "stop_id": cfg.stop_id, "vehicles": len(store)}

    @app.get("/info")
    def info() -> dict:
        return {
            "app": "smartbus-edge",
            "stop_id": cfg.stop_id,
            "stop_name": cfg.stop_name,
            "version": cfg.version,
            "node": cfg.node,
            "route_id": cfg.route_id,
            "stop_distance_m": cfg.stop_distance_m,
            "stale_after_s": cfg.stale_after_s,
            "dwell_time_s": cfg.dwell_time_s,
            "uptime_s": uptime_s(),
        }

    @app.get("/stats")
    def stats() -> dict:
        return {
            "uptime_s": uptime_s(),
            "known_bus_records": len(store),
            "telemetry_requests": metrics.snapshot(),
            "scope": "process-local; resets on restart; not aggregated across replicas",
        }

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(DASHBOARD, media_type="text/html")

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Layanan ETA edge Smart Bus Stop.")
    parser.add_argument("--routes", default=None, help="Berkas rute (default: env ROUTES_FILE).")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)

    settings = load_settings(args.routes)
    host = args.host or settings.host
    port = args.port or settings.port
    uvicorn.run(create_app(settings), host=host, port=port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
