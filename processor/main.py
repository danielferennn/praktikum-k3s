"""Stateless ingress processor for the Smart Bus Stop telemetry pipeline."""

from __future__ import annotations

import json
import math
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from edge.eta import classify_stop_relevance

DEFAULT_ETA_URL = "http://eta-halte-a.smartbus.svc.cluster.local:8101"
DEFAULT_ROUTES_FILE = "simulator/routes.json"
DEFAULT_TIMEOUT_S = 2.0
MAX_TIMEOUT_S = 10.0
DEFAULT_PORT = 8100
MIN_PORT = 1
MAX_PORT = 65535
MIN_IDENTIFIER_LENGTH = 1
MAX_IDENTIFIER_LENGTH = 64
MAX_SPEED_KMH = 200
DEFAULT_HOST = "0.0.0.0"
MAX_PROGRESS_ERROR = "progress_m tidak boleh melebihi panjang rute"
EXPECTED_DOMAIN_CODES = {"route_mismatch", "future_timestamp"}
FORWARDED_RESPONSE_HEADERS = ("x-stop", "x-version", "x-node")


class Telemetry(BaseModel):
    """Ingress schema compatible with the state-owning ETA API."""

    model_config = ConfigDict(extra="forbid")

    bus_id: str = Field(
        min_length=MIN_IDENTIFIER_LENGTH, max_length=MAX_IDENTIFIER_LENGTH
    )
    trip_id: str = Field(
        min_length=MIN_IDENTIFIER_LENGTH, max_length=MAX_IDENTIFIER_LENGTH
    )
    route_id: str = Field(
        min_length=MIN_IDENTIFIER_LENGTH, max_length=MAX_IDENTIFIER_LENGTH
    )
    seq: int = Field(ge=0)
    ts_ms: int = Field(gt=0)
    progress_m: float = Field(ge=0)
    speed_kmh: float = Field(ge=0, le=MAX_SPEED_KMH)
    status: str = "running"


@dataclass(frozen=True)
class Settings:
    """Immutable route and downstream configuration; no per-bus state."""

    eta_url: str
    route_id: str
    route_length_m: float
    route_stops: tuple[tuple[str, str, float], ...]
    timeout_s: float = DEFAULT_TIMEOUT_S
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT


def load_settings(routes_file: str | None = None) -> Settings:
    """Load route metadata and bounded HTTP settings from the environment."""
    path = Path(routes_file or os.getenv("ROUTES_FILE", DEFAULT_ROUTES_FILE))
    try:
        route = json.loads(path.read_text(encoding="utf-8"))
        route_id = str(route["route_id"])
        route_length_m = float(route["length_m"])
        stops = tuple(
            (str(stop["stop_id"]), str(stop["name"]), float(stop["distance_m"]))
            for stop in route["stops"]
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"konfigurasi rute tidak valid: {path}") from exc

    if not route_id or not math.isfinite(route_length_m) or route_length_m <= 0 or not stops:
        raise ValueError(f"konfigurasi rute tidak valid: {path}")
    if any(
        not stop_id
        or not math.isfinite(distance_m)
        or not 0 <= distance_m <= route_length_m
        for stop_id, _name, distance_m in stops
    ):
        raise ValueError(f"posisi halte di luar panjang rute: {path}")

    eta_url = os.getenv("ETA_URL", DEFAULT_ETA_URL).rstrip("/")
    timeout_s = float(os.getenv("ETA_TIMEOUT_S", str(DEFAULT_TIMEOUT_S)))
    port = int(os.getenv("PORT", str(DEFAULT_PORT)))
    if (
        not eta_url
        or not math.isfinite(timeout_s)
        or not 0 < timeout_s <= MAX_TIMEOUT_S
    ):
        raise ValueError(f"ETA_URL harus valid dan ETA_TIMEOUT_S harus 0–{MAX_TIMEOUT_S}")
    if not MIN_PORT <= port <= MAX_PORT:
        raise ValueError("PORT harus berada pada rentang 1–65535")

    return Settings(
        eta_url=eta_url,
        route_id=route_id,
        route_length_m=route_length_m,
        route_stops=tuple(sorted(stops, key=lambda stop: stop[2])),
        timeout_s=timeout_s,
        host=os.getenv("HOST", DEFAULT_HOST),
        port=port,
    )


def _expected_eta_response(response: httpx.Response) -> bool:
    """Accept only the ETA service's explicit accepted/rejected contracts."""
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False

    if response.status_code == HTTPStatus.ACCEPTED:
        return body.get("accepted") is True and body.get("status") == "accepted"
    if response.status_code == HTTPStatus.CONFLICT:
        return (
            body.get("accepted") is False
            and body.get("status") in {"duplicate", "out_of_order"}
        )
    if response.status_code == HTTPStatus.BAD_REQUEST:
        detail = body.get("detail")
        return isinstance(detail, dict) and detail.get("code") in EXPECTED_DOMAIN_CODES
    return False


def create_app(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Build a processor whose only authoritative state remains in the ETA API."""
    cfg = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        timeout = httpx.Timeout(cfg.timeout_s)
        async with httpx.AsyncClient(
            base_url=f"{cfg.eta_url}/",
            timeout=timeout,
            transport=transport,
        ) as client:
            app.state.eta_client = client
            yield

    app = FastAPI(
        title="Smart Bus Stop Telemetry Processor",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = cfg

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready(request: Request) -> dict:
        try:
            response = await request.app.state.eta_client.get("health")
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail={"code": "eta_unavailable"}
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail={"code": "eta_unavailable"}
            ) from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail={"code": "eta_unavailable"}
            ) from exc
        if response.status_code != HTTPStatus.OK or not isinstance(body, dict) or body.get("status") != "ok":
            raise HTTPException(status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail={"code": "eta_unavailable"})
        return {"ready": True, "downstream": "eta"}

    @app.post("/telemetry")
    async def ingest(telemetry: Telemetry, request: Request) -> Response:
        if telemetry.route_id != cfg.route_id:
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST,
                detail={
                    "code": "route_mismatch",
                    "message": f"rute {telemetry.route_id} tidak dikenal processor",
                },
            )
        if (
            not math.isfinite(telemetry.progress_m)
            or not math.isfinite(telemetry.speed_kmh)
            or telemetry.progress_m > cfg.route_length_m
        ):
            raise HTTPException(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                detail={"code": "invalid_route_progress", "message": MAX_PROGRESS_ERROR},
            )

        projection = ",".join(
            f"{stop_id}:{classify_stop_relevance(telemetry.progress_m, distance_m)}"
            for stop_id, _name, distance_m in cfg.route_stops
        )
        try:
            downstream = await request.app.state.eta_client.post(
                "telemetry", json=telemetry.model_dump()
            )
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=HTTPStatus.GATEWAY_TIMEOUT, detail={"code": "eta_timeout"}
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail={"code": "eta_unavailable"}
            ) from exc

        if not _expected_eta_response(downstream):
            raise HTTPException(
                status_code=HTTPStatus.BAD_GATEWAY,
                detail={
                    "code": "unexpected_eta_response",
                    "status_code": downstream.status_code,
                },
            )

        headers = {"X-Stop-Relevance": projection}
        for name in FORWARDED_RESPONSE_HEADERS:
            value = downstream.headers.get(name)
            if value is not None:
                headers[name] = value
        headers["Content-Type"] = downstream.headers.get(
            "content-type", "application/json"
        )
        return Response(
            content=downstream.content,
            status_code=downstream.status_code,
            headers=headers,
        )

    return app


def main() -> int:
    settings = load_settings()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="warning",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
