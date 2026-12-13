"""Cetak satu sampel telemetri sintetis tanpa mengirimkannya."""

import json
import time
import uuid

if __name__ == "__main__":
    sample_id = uuid.uuid4().hex
    print(json.dumps({
        "bus_id": f"uji-{sample_id}",
        "trip_id": f"trip-{sample_id}",
        "route_id": "SBY-EAST",
        "seq": 1,
        "ts_ms": time.time_ns() // 1_000_000,
        "progress_m": 1000,
        "speed_kmh": 24,
        "status": "running",
    }))
