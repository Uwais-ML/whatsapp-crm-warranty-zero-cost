import os
import time

import pytest
from fastapi.testclient import TestClient

from Backend.Public_facing import app


@pytest.mark.skipif(
    os.getenv("RUN_API_LATENCY_TESTS") != "1",
    reason="Set RUN_API_LATENCY_TESTS=1 to measure the live PostgreSQL-backed endpoint.",
)
def test_offers_endpoint_latency_per_request(record_property):
    request_count = 5
    latency_budget_ms = float(os.getenv("API_LATENCY_BUDGET_MS", "2000"))
    samples_ms = []

    with TestClient(app) as client:
        warmup = client.get("/offers")
        assert warmup.status_code == 200, warmup.text

        for _ in range(request_count):
            started_at = time.perf_counter()
            response = client.get("/offers")
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            assert response.status_code == 200, response.text
            samples_ms.append(elapsed_ms)

    record_property("request_latency_ms", samples_ms)
    record_property("max_request_latency_ms", max(samples_ms))
    print(f"GET /offers latency per request (ms): {[round(value, 2) for value in samples_ms]}")
    assert max(samples_ms) <= latency_budget_ms, (
        f"GET /offers exceeded {latency_budget_ms:.0f} ms: "
        f"{[round(value, 2) for value in samples_ms]}"
    )
