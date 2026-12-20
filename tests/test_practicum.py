"""Verifikasi kontrak publik SmartBus tanpa cluster atau akses jaringan lab."""

import json
import os
import socket
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from edge.eta import compute_eta
from processor.main import create_app, load_settings

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ROOT / "simulator/routes.json"
STARTUP_TIMEOUT_S = 5
COMMAND_TIMEOUT_S = 5


def cli(*args):
    return subprocess.check_output(
        [sys.executable, *args], cwd=ROOT, text=True, timeout=COMMAND_TIMEOUT_S
    )


def sample():
    return json.loads(cli("simulator/make_sample.py"))


@contextmanager
def service(*args, **config):
    """Jalankan entry point README pada port loopback yang tidak dipatok."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "HOST": "127.0.0.1",
        "PORT": str(port),
        "ROUTES_FILE": str(ROUTES),
        **config,
    }
    with subprocess.Popen([sys.executable, *args], cwd=ROOT, env=env) as process:
        try:
            with httpx.Client(base_url=url, timeout=1, trust_env=False) as client:
                deadline = time.monotonic() + STARTUP_TIMEOUT_S
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get("/ready").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.05)
                else:
                    raise RuntimeError(f"Layanan lokal tidak Ready: {args}; exit={process.poll()}")
                yield client
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=STARTUP_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


class EstimateTest(unittest.TestCase):
    def test_moving_stopped_passed_and_stale(self):
        vehicle = sample()
        now = vehicle["ts_ms"]
        self.assertEqual(compute_eta(vehicle, 1600, now)["eta_seconds"], 90.0)
        for state, data, clock in (
            ("stopped", dict(vehicle, speed_kmh=0), now),
            ("passed", dict(vehicle, progress_m=1700), now),
            ("stale", vehicle, now + 61_000),
        ):
            with self.subTest(state=state):
                result = compute_eta(data, 1600, clock)
                self.assertEqual(result["state"], state)
                self.assertIsNone(result["eta_seconds"])


class LocalPracticumTest(unittest.TestCase):
    def test_readme_services_and_simulator(self):
        with (
            service("edge/main.py", STOP_ID="halte-a", DWELL_TIME_S="0") as eta,
            service("-m", "processor.main", ETA_URL=str(eta.base_url)) as processor,
        ):
            vehicle = sample()
            self.assertEqual(processor.get("/health").json()["status"], "ok")
            self.assertEqual(processor.get("/ready").json()["downstream"], "eta")
            self.assertEqual(eta.get("/health").json()["stop_id"], "halte-a")
            self.assertTrue(eta.get("/ready").json()["ready"])
            self.assertEqual(eta.get("/info").json()["stop_distance_m"], 1600)
            self.assertIn("text/html", eta.get("/").headers["content-type"])
            first = processor.post("/telemetry", json=vehicle)
            self.assertEqual(first.status_code, 202)
            self.assertIs(first.json()["accepted"], True)
            self.assertIn("halte-a:upcoming", first.headers["X-Stop-Relevance"])
            duplicate = processor.post("/telemetry", json=vehicle)
            self.assertEqual((duplicate.status_code, duplicate.json()["status"]), (409, "duplicate"))
            older = eta.post("/telemetry", json=dict(vehicle, seq=0))
            self.assertEqual((older.status_code, older.json()["status"]), (409, "out_of_order"))
            saved = eta.get("/vehicles").json()["vehicles"][0]
            self.assertEqual({key: saved[key] for key in vehicle}, vehicle)
            arrival = eta.get("/eta").json()["arrivals"][0]
            self.assertEqual((arrival["bus_id"], arrival["eta_seconds"]), (vehicle["bus_id"], 90.0))

            for target, prefix in ((eta, "langsung"), (processor, "melalui")):
                with self.subTest(prefix=prefix):
                    output = cli(
                        "simulator/simulator.py", "--endpoints", str(target.base_url.join("telemetry")),
                        "--bus-prefix", prefix, "--buses", "1", "--ticks", "2", "--no-realtime",
                    )
                    self.assertIn("terkirim=2 diterima=2 gagal=0", output)
            vehicles = {bus["bus_id"]: bus for bus in eta.get("/vehicles").json()["vehicles"]}
            self.assertEqual(vehicles["langsung-01"]["seq"], 2)
            self.assertEqual(vehicles["melalui-01"]["seq"], 2)
            counters = eta.get("/stats").json()["telemetry_requests"]
            self.assertEqual((counters["accepted"], counters["duplicate_or_out_of_order"]), (5, 2))
        with service("edge/main.py", STOP_ID="halte-a", DWELL_TIME_S="45") as fresh:
            self.assertEqual(fresh.get("/vehicles").json()["vehicles"], [])
            self.assertEqual(fresh.get("/info").json()["dwell_time_s"], 45)

    def test_both_paths_reject_progress_outside_route(self):
        with (
            service("edge/main.py", STOP_ID="halte-a") as eta,
            service("-m", "processor.main", ETA_URL=str(eta.base_url)) as processor,
        ):
            vehicle = dict(sample(), progress_m=5201)
            for target in (eta, processor):
                response = target.post("/telemetry", json=vehicle)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"]["code"], "invalid_route_progress")
            self.assertEqual(eta.get("/vehicles").json()["vehicles"], [])


class DownstreamTest(unittest.TestCase):
    def test_processor_reports_downstream_failures(self):
        vehicle = sample()
        for fail, status, code in (
            (httpx.ConnectError, 503, "eta_unavailable"),
            (httpx.ReadTimeout, 504, "eta_timeout"),
            (None, 502, "unexpected_eta_response"),
        ):
            with self.subTest(code=code):
                def downstream(request, failure=fail):
                    if failure is not None:
                        raise failure("kegagalan uji", request=request)
                    return httpx.Response(500, json={"detail": "galat uji"})

                app = create_app(load_settings(str(ROUTES)), transport=httpx.MockTransport(downstream))
                with TestClient(app) as client:
                    self.assertEqual(client.get("/health").status_code, 200)
                    self.assertEqual(client.get("/ready").status_code, 503)
                    response = client.post("/telemetry", json=vehicle)
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.json()["detail"]["code"], code)
