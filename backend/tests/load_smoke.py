"""Local 100-request concurrency smoke test; exits non-zero on 5xx or p95 regression."""
import os
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_data = tempfile.TemporaryDirectory()
os.environ['MARSHRUT_DATA_DIR'] = _data.name

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

REQUESTS = 100
WORKERS = 50
TARGET_P95_MS = 300


def payload(index):
    return {
        'description': f'На маршруте {index} сломался автобус, рейс остановлен у конечной',
        'place': 'Тестовая улица',
        'time': '',
        'routes': str(index),
        'duration_minutes': 60,
        'details': '',
        'safety_confirmed': False,
        'detour_confirmed': False,
        'stops_known': False,
        'turnaround_confirmed': False,
        'reserve_available': False,
        'release_adjustment_confirmed': False,
    }


def send(client, index):
    started = time.perf_counter()
    response = client.post('/api/analyze', json=payload(index))
    return response.status_code, (time.perf_counter() - started) * 1000


with TestClient(app, raise_server_exceptions=False) as client:
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(lambda i: send(client, i), range(REQUESTS)))

statuses = [status for status, _ in results]
latencies = [latency for _, latency in results]
p95 = sorted(latencies)[int(len(latencies) * .95) - 1]
print(f'requests={REQUESTS} workers={WORKERS} statuses={dict((s, statuses.count(s)) for s in sorted(set(statuses)))}')
print(f'latency_ms min={min(latencies):.1f} median={statistics.median(latencies):.1f} p95={p95:.1f} max={max(latencies):.1f} target_p95<{TARGET_P95_MS}')
if any(status >= 500 for status in statuses) or p95 >= TARGET_P95_MS:
    raise SystemExit(1)
