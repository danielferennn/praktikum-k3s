"""Simulator GPS bus untuk Smart Bus Stop (data sintetis, deterministik).

Simulator hanya bertugas menghasilkan telemetri dan mengirimkannya lewat HTTP
ke satu atau beberapa layanan ETA. Tidak ada logika ETA di sini.

Contoh:

    python simulator/simulator.py --endpoints http://127.0.0.1:8101/telemetry
    python simulator/simulator.py --buses 4 --scenario stop --ticks 30
"""

from __future__ import annotations

import argparse
import json
import math
import random
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

SCENARIOS = ("normal", "stop", "slowdown")
STOP_APPROACH_M = 120.0          # jarak mulai melambat menuju halte
STOP_APPROACH_SPEED_KMH = 12.0   # kecepatan maksimum di area halte


def load_route(path: str | Path) -> dict:
    """Baca berkas rute dan pastikan struktur minimalnya benar."""
    route = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("route_id", "length_m", "stops"):
        if key not in route:
            raise ValueError(f"berkas rute tidak memiliki field '{key}'")
    if float(route["length_m"]) <= 0:
        raise ValueError("length_m harus lebih besar dari 0")
    if not route["stops"]:
        raise ValueError("rute harus memiliki minimal satu halte")
    for stop in route["stops"]:
        if not 0 <= float(stop["distance_m"]) <= float(route["length_m"]):
            # ``get`` agar pesan galat tidak berubah menjadi KeyError.
            raise ValueError(f"jarak halte {stop.get('stop_id', '?')} di luar panjang rute")
    return route


def parse_bus_positions(raw: str) -> list[float]:
    """Parse posisi awal bus dalam meter dari argumen CLI."""
    try:
        positions = [float(value.strip()) for value in raw.split(",")]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "posisi bus harus berupa angka dalam meter, dipisah koma"
        ) from exc
    if not positions or any(not math.isfinite(position) for position in positions):
        raise argparse.ArgumentTypeError("posisi bus harus berupa angka finite")
    return positions


@dataclass
class Bus:
    """Keadaan satu bus pada satu waktu."""

    bus_id: str
    trip: int
    seq: int
    progress_m: float
    speed_kmh: float = 0.0
    status: str = "running"

    @property
    def trip_id(self) -> str:
        return f"{self.bus_id}-t{self.trip:03d}"


class Simulator:
    """Menggerakkan beberapa bus pada satu rute, tanpa I/O jaringan."""

    def __init__(
        self,
        route: dict,
        *,
        buses: int = 2,
        seed: int = 42,
        interval_s: float = 2.0,
        base_speed_kmh: float = 24.0,
        scenario: str = "normal",
        stop_after_s: float = 10.0,
        stop_duration_s: float = 40.0,
        slowdown_duration_s: float = 40.0,
        bus_prefix: str = "bus",
        initial_positions_m: list[float] | None = None,
    ) -> None:
        if buses < 1:
            raise ValueError("jumlah bus minimal 1")
        if scenario not in SCENARIOS:
            raise ValueError(f"scenario harus salah satu dari {SCENARIOS}")
        if not bus_prefix:
            raise ValueError("prefix bus tidak boleh kosong")
        self.route = route
        self.length_m = float(route["length_m"])
        self.stop_positions = [float(s["distance_m"]) for s in route["stops"]]
        self.interval_s = interval_s
        self.base_speed_kmh = base_speed_kmh
        self.scenario = scenario
        self.stop_after_s = stop_after_s
        self.stop_duration_s = stop_duration_s
        self.slowdown_duration_s = slowdown_duration_s
        self._tick = 0
        if initial_positions_m is None:
            initial_positions = [self.length_m * i / buses for i in range(buses)]
        else:
            if len(initial_positions_m) != buses:
                raise ValueError("jumlah posisi awal harus sama dengan jumlah bus")
            try:
                initial_positions = [float(position) for position in initial_positions_m]
            except (TypeError, ValueError) as exc:
                raise ValueError("posisi awal harus berupa angka finite dalam meter") from exc
            if any(
                not math.isfinite(position) or not 0 <= position < self.length_m
                for position in initial_positions
            ):
                raise ValueError(
                    f"setiap posisi awal harus berada pada 0 <= meter < {self.length_m:g}"
                )
        # A per-run prefix isolates fresh demo telemetry from stored sequence numbers.
        self.buses = [
            Bus(
                bus_id=f"{bus_prefix}-{i + 1:02d}",
                trip=1,
                seq=0,
                progress_m=initial_positions[i],
            )
            for i in range(buses)
        ]
        self._scenario_bus = self.buses[0]
        self._rng = {bus.bus_id: random.Random(seed * 1000 + i) for i, bus in enumerate(self.buses)}

    # ------------------------------------------------------------------ #
    def elapsed_s(self) -> float:
        return self._tick * self.interval_s

    def _scenario_factor(self, bus: Bus) -> tuple[float, str | None]:
        """Faktor kecepatan dan status paksaan untuk skenario aktif."""
        if bus is not self._scenario_bus:
            return 1.0, None
        elapsed = self.elapsed_s()
        if self.scenario == "stop":
            if self.stop_after_s <= elapsed < self.stop_after_s + self.stop_duration_s:
                return 0.0, "stopped"
        if self.scenario == "slowdown" and elapsed < self.slowdown_duration_s:
            return 0.3, "slowdown"
        return 1.0, None

    def _distance_to_next_stop(self, progress_m: float) -> float | None:
        ahead = [pos - progress_m for pos in self.stop_positions if pos >= progress_m]
        return min(ahead) if ahead else None

    def tick(self, now_ms: int | None = None) -> list[dict]:
        """Majukan simulasi satu langkah dan kembalikan daftar telemetri.

        ``now_ms`` dapat diinjeksi agar pengujian deterministik; bila kosong
        dipakai waktu dinding saat ini.
        """
        self._tick += 1
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        samples: list[dict] = []

        for bus in self.buses:
            factor, forced_status = self._scenario_factor(bus)
            speed_kmh = self.base_speed_kmh * factor * self._rng[bus.bus_id].uniform(0.9, 1.1)
            status = forced_status or "running"

            # Perlambatan wajar saat mendekati halte berikutnya.
            ahead = self._distance_to_next_stop(bus.progress_m)
            if speed_kmh > 0 and ahead is not None and ahead <= STOP_APPROACH_M:
                speed_kmh = min(speed_kmh, STOP_APPROACH_SPEED_KMH)

            bus.progress_m += (speed_kmh / 3.6) * self.interval_s
            while bus.progress_m >= self.length_m:
                # Selesai satu putaran: mulai trip baru dari awal rute.
                bus.progress_m -= self.length_m
                bus.trip += 1
                bus.seq = 0

            bus.speed_kmh = round(speed_kmh, 2)
            bus.status = status
            bus.seq += 1
            samples.append(
                {
                    "bus_id": bus.bus_id,
                    "trip_id": bus.trip_id,
                    "route_id": self.route["route_id"],
                    "seq": bus.seq,
                    "ts_ms": now_ms,
                    "progress_m": round(bus.progress_m, 1),
                    "speed_kmh": bus.speed_kmh,
                    "status": bus.status,
                }
            )
        return samples


class Publisher:
    """Kirim telemetri ke semua endpoint; kegagalan satu endpoint tidak menghentikan yang lain."""

    def __init__(self, endpoints: list[str], timeout_s: float = 2.0) -> None:
        if not endpoints:
            raise ValueError("minimal satu endpoint telemetri diperlukan")
        self.endpoints = [url.rstrip("/") for url in endpoints]
        self.client = httpx.Client(timeout=timeout_s)
        self.sent = 0
        self.accepted = 0
        self.failed = 0
        self._warned: set[str] = set()

    def publish(self, samples: list[dict]) -> None:
        for sample in samples:
            for url in self.endpoints:
                self.sent += 1
                try:
                    response = self.client.post(url, json=sample)
                except httpx.HTTPError as exc:
                    self.failed += 1
                    self._warn_once(url, f"tidak dapat dihubungi ({type(exc).__name__})")
                    continue
                if response.status_code in (200, 201, 202):
                    self.accepted += 1
                elif response.status_code == 409:
                    pass  # duplikat/out-of-order: normal, bukan kegagalan
                else:
                    self.failed += 1
                    self._warn_once(url, f"HTTP {response.status_code}")

    def _warn_once(self, url: str, message: str) -> None:
        if url not in self._warned:
            self._warned.add(url)
            print(f"[peringatan] {url}: {message}", file=sys.stderr)

    def close(self) -> None:
        self.client.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Simulator GPS Smart Bus Stop (data sintetis).")
    parser.add_argument("--routes", default="simulator/routes.json", help="Berkas konfigurasi rute.")
    parser.add_argument(
        "--endpoints",
        default="http://127.0.0.1:8101/telemetry,http://127.0.0.1:8102/telemetry",
        help="Daftar URL /telemetry, dipisah koma.",
    )
    parser.add_argument("--buses", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--interval", type=float, default=2.0, help="Interval sampel (detik).")
    parser.add_argument("--speed", type=float, default=24.0, help="Kecepatan dasar (km/jam).")
    parser.add_argument("--bus-prefix", default="bus", help="Prefix ID bus untuk run ini.")
    parser.add_argument(
        "--bus-positions",
        type=parse_bus_positions,
        default=None,
        metavar="M1,M2,...",
        help="Posisi awal bus dalam meter, satu nilai per bus sesuai urutan ID.",
    )
    parser.add_argument("--scenario", choices=SCENARIOS, default="normal")
    parser.add_argument("--stop-after", type=float, default=10.0, help="Mulai berhenti setelah N detik.")
    parser.add_argument("--stop-duration", type=float, default=40.0)
    parser.add_argument("--slowdown-duration", type=float, default=40.0)
    parser.add_argument("--ticks", type=int, default=0, help="Berhenti setelah N tick (0 = tanpa batas).")
    parser.add_argument("--duration", type=float, default=0.0, help="Batas waktu nyata (detik).")
    parser.add_argument("--no-realtime", action="store_true", help="Jalankan secepat mungkin (tanpa tidur).")
    parser.add_argument("--dry-run", action="store_true", help="Cetak telemetri, tanpa HTTP.")
    parser.add_argument("--print-every", type=int, default=5, help="Cetak ringkasan tiap N tick (0 = mati).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    route = load_route(args.routes)
    try:
        simulator = Simulator(
            route,
            buses=args.buses,
            seed=args.seed,
            interval_s=args.interval,
            base_speed_kmh=args.speed,
            scenario=args.scenario,
            stop_after_s=args.stop_after,
            stop_duration_s=args.stop_duration,
            slowdown_duration_s=args.slowdown_duration,
            bus_prefix=args.bus_prefix,
            initial_positions_m=args.bus_positions,
        )
    except ValueError as exc:
        parser.error(str(exc))

    endpoints = [item.strip() for item in args.endpoints.split(",") if item.strip()]
    publisher = None if args.dry_run else Publisher(endpoints)

    stopping = {"flag": False}

    def handle_signal(signum, _frame):
        stopping["flag"] = True
        print(f"\n[isyarat] {signal.Signals(signum).name} diterima, berhenti...")

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    print(
        f"[mulai] rute={route['route_id']} bus={args.buses} seed={args.seed} "
        f"skenario={args.scenario} interval={args.interval}s"
    )
    started = time.monotonic()
    ticks = 0
    try:
        while not stopping["flag"]:
            samples = simulator.tick()
            ticks += 1
            if args.dry_run:
                for sample in samples:
                    print(json.dumps(sample))
            else:
                publisher.publish(samples)
            if args.print_every and ticks % args.print_every == 0:
                bus = simulator.buses[0]
                print(
                    f"[t={simulator.elapsed_s():.0f}s] {bus.bus_id} progress={bus.progress_m:.0f}m "
                    f"kecepatan={bus.speed_kmh:.1f}km/j status={bus.status}"
                )
            if args.ticks and ticks >= args.ticks:
                break
            if args.duration and time.monotonic() - started >= args.duration:
                break
            if not args.no_realtime:
                deadline = time.monotonic() + args.interval
                while time.monotonic() < deadline and not stopping["flag"]:
                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    finally:
        if publisher is not None:
            print(f"[statistik] terkirim={publisher.sent} diterima={publisher.accepted} gagal={publisher.failed}")
            publisher.close()
        print(f"[selesai] {ticks} tick")
    return 0


if __name__ == "__main__":
    sys.exit(main())
