"""Perhitungan ETA dan penyimpanan telemetri (tanpa FastAPI).

Rumus:

    sisa_jarak = jarak_halte - progress_bus
    ETA_detik  = sisa_jarak / kecepatan_mps

Aturan penting untuk praktikum:
  * Bus berhenti **tidak** mendapat ETA 0 detik; statusnya ``stopped``.
  * Bus yang sudah melewati halte dikeluarkan dari daftar kedatangan (``passed``).
  * Telemetri kedaluwarsa dikeluarkan dari kedatangan (``stale``).
  * Keadaan disimpan di memori proses; restart Pod menghapusnya (lihat README).
"""

from __future__ import annotations

import threading
import time

KMH_TO_MPS = 1.0 / 3.6

#: Umur telemetri (detik) sebelum dianggap kedaluwarsa.
DEFAULT_STALE_AFTER_S = 60.0

#: Ambang jarak (meter) yang menentukan status bus terhadap halte.
ARRIVAL_THRESHOLD_M = 80.0   # sisa jarak <= ini: ``arriving``/``at_stop``
PASSED_TOLERANCE_M = 30.0    # sisa jarak < -ini: bus dianggap sudah lewat
#: Jarak diagnostik saat halte disebut sedang didekati, selaras dengan simulasi.
STOP_RELEVANCE_APPROACH_M = 120.0

#: Kecepatan minimum (km/jam) agar bus dianggap bergerak.
MIN_MOVING_SPEED_KMH = 1.0

#: Toleransi clock skew untuk telemetri yang datang "dari masa depan".
MAX_FUTURE_SKEW_MS = 120_000


def now_ms() -> int:
    return int(time.time() * 1000)


def compute_eta(
    telemetry: dict,
    stop_distance_m: float,
    now: int,
    *,
    stale_after_s: float = DEFAULT_STALE_AFTER_S,
    dwell_time_s: float = 0.0,
) -> dict:
    """Hitung ETA satu sampel telemetri terhadap satu halte.

    Mengembalikan dict siap dikirim ke dasbor. Hanya status ``approaching``,
    ``arriving``, dan ``at_stop`` yang memiliki ``eta_seconds``.
    """
    age_ms = max(0, now - telemetry["ts_ms"])
    remaining_m = stop_distance_m - telemetry["progress_m"]
    speed_kmh = telemetry["speed_kmh"]

    entry = {
        "bus_id": telemetry["bus_id"],
        "trip_id": telemetry["trip_id"],
        "route_id": telemetry["route_id"],
        "progress_m": telemetry["progress_m"],
        "speed_kmh": speed_kmh,
        "remaining_m": round(remaining_m, 1),
        "age_ms": age_ms,
        "state": None,
        "eta_seconds": None,
        "note": None,
    }

    if age_ms > stale_after_s * 1000:
        entry["state"] = "stale"
        entry["note"] = f"telemetri berumur {age_ms / 1000:.0f} detik"
    elif remaining_m < -PASSED_TOLERANCE_M:
        entry["state"] = "passed"
        entry["note"] = "bus sudah melewati halte pada trip ini"
    elif speed_kmh < MIN_MOVING_SPEED_KMH:
        entry["state"] = "at_stop" if remaining_m <= ARRIVAL_THRESHOLD_M else "stopped"
        entry["note"] = "bus berhenti; ETA tidak dapat diprediksi"
    else:
        eta_seconds = max(0.0, remaining_m) / (speed_kmh * KMH_TO_MPS) + dwell_time_s
        entry["eta_seconds"] = round(eta_seconds, 1)
        if remaining_m <= ARRIVAL_THRESHOLD_M:
            entry["state"] = "arriving"
        else:
            entry["state"] = "approaching"
        if dwell_time_s > 0:
            entry["note"] = f"termasuk dwell time {dwell_time_s:.0f} detik (v2)"

    return entry


def build_eta(
    vehicles: dict[str, dict],
    stop_distance_m: float,
    now: int,
    *,
    stale_after_s: float = DEFAULT_STALE_AFTER_S,
    dwell_time_s: float = 0.0,
) -> dict:
    """Susun daftar kedatangan terurut dari seluruh bus yang diketahui."""
    arrivals: list[dict] = []
    excluded: list[dict] = []

    for bus_id in sorted(vehicles):
        entry = compute_eta(
            vehicles[bus_id], stop_distance_m, now, stale_after_s=stale_after_s, dwell_time_s=dwell_time_s
        )
        if entry["state"] in ("passed", "stale"):
            excluded.append(entry)
        else:
            arrivals.append(entry)

    # ETA terkecil lebih dulu; bus tanpa ETA diletakkan di akhir.
    arrivals.sort(key=lambda item: (item["eta_seconds"] is None, item["eta_seconds"] or 0.0, item["bus_id"]))
    return {"arrivals": arrivals, "excluded": excluded}


def classify_stop_relevance(progress_m: float, stop_distance_m: float) -> str:
    """Klasifikasikan stop sepanjang rute yang bergerak pada progress menaik."""
    remaining_m = stop_distance_m - progress_m
    if remaining_m < -PASSED_TOLERANCE_M:
        return "passed"
    if remaining_m <= ARRIVAL_THRESHOLD_M:
        return "reached"
    if remaining_m <= STOP_RELEVANCE_APPROACH_M:
        return "approaching"
    return "upcoming"


def build_stop_relevance(
    vehicles: dict[str, dict],
    stops: tuple[tuple[str, str, float], ...],
    now: int,
    *,
    stale_after_s: float = DEFAULT_STALE_AFTER_S,
) -> list[dict]:
    """Buat diagnostik stop terurut dari snapshot bus tanpa menyimpan state."""
    ordered_stops = sorted(stops, key=lambda stop: stop[2])
    result = []
    for bus_id in sorted(vehicles):
        telemetry = vehicles[bus_id]
        stop_results = []
        for stop_id, name, distance_m in ordered_stops:
            eta = compute_eta(telemetry, distance_m, now, stale_after_s=stale_after_s)
            stop_results.append(
                {
                    "stop_id": stop_id,
                    "name": name,
                    "distance_m": distance_m,
                    "remaining_m": eta["remaining_m"],
                    "relevance": classify_stop_relevance(
                        telemetry["progress_m"], distance_m
                    ),
                    "eta_state": eta["state"],
                }
            )
        result.append(
            {
                "bus_id": bus_id,
                "trip_id": telemetry["trip_id"],
                "route_id": telemetry["route_id"],
                "direction": "increasing_progress",
                "progress_m": telemetry["progress_m"],
                "age_ms": max(0, now - telemetry["ts_ms"]),
                "stops": stop_results,
            }
        )
    return result


class TelemetryStore:
    """Menyimpan satu telemetri terakhir per bus (hanya trip terbaru)."""

    def __init__(self, route_id: str) -> None:
        self.route_id = route_id
        self._vehicles: dict[str, dict] = {}
        self._max_ts_ms: dict[str, int] = {}
        self._lock = threading.Lock()

    def ingest(self, telemetry: dict, now: int | None = None) -> tuple[str, str | None]:
        """Simpan sampel dengan seq per-trip dan high-water ts_ms per bus.

        Trip berbeda perlu ts_ms lebih besar dari semua sampel yang diterima. Pada tie
        timestamp lintas-trip, sampel yang datang kemudian ditolak dan trip yang lebih
        dulu diterima tetap tersimpan; hasil tie bergantung pada urutan kedatangan.
        Same-trip seq tetap menentukan duplicate/out-of-order.
        Status: ``accepted``, ``duplicate``, ``out_of_order``, ``route_mismatch``,
        ``future_timestamp``.
        """
        now = now if now is not None else now_ms()
        if telemetry["route_id"] != self.route_id:
            return "route_mismatch", f"rute {telemetry['route_id']} tidak dilayani halte ini"
        if telemetry["ts_ms"] > now + MAX_FUTURE_SKEW_MS:
            return "future_timestamp", "ts_ms berada jauh di masa depan"

        with self._lock:
            bus_id = telemetry["bus_id"]
            current = self._vehicles.get(bus_id)
            max_ts_ms = self._max_ts_ms.get(bus_id, 0)
            if current is not None:
                if current["trip_id"] == telemetry["trip_id"]:
                    if telemetry["seq"] == current["seq"]:
                        return "duplicate", "seq sudah diterima"
                    if telemetry["seq"] < current["seq"]:
                        return "out_of_order", f"seq {telemetry['seq']} < {current['seq']}"
                elif telemetry["ts_ms"] <= max_ts_ms:
                    return "out_of_order", "ts_ms trip baru tidak lebih baru"
            self._vehicles[bus_id] = dict(telemetry)
            self._max_ts_ms[bus_id] = max(max_ts_ms, telemetry["ts_ms"])
        return "accepted", None

    def latest(self) -> dict[str, dict]:
        """Salinan telemetri terakhir per bus."""
        with self._lock:
            return {bus_id: dict(item) for bus_id, item in self._vehicles.items()}

    def snapshots(self, now: int | None = None) -> list[dict]:
        """Daftar telemetri + umur data (dipakai dasbor operator)."""
        now = now if now is not None else now_ms()
        with self._lock:
            items = [dict(item) for item in self._vehicles.values()]
        for item in items:
            item["age_ms"] = max(0, now - item["ts_ms"])
        items.sort(key=lambda item: item["bus_id"])
        return items

    def __len__(self) -> int:
        with self._lock:
            return len(self._vehicles)
