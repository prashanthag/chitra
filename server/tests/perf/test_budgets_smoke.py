"""Latency budgets (Server-Timing app time) on a live server."""
import re

import pytest

pytestmark = pytest.mark.perf


def app_ms(resp) -> float:
    return float(re.search(r"app;dur=([\d.]+)", resp.headers["Server-Timing"]).group(1))


@pytest.mark.req("REQ-PERF-001", "REQ-HTTP-001")
def test_health_within_budget(live):
    srv = live()
    with srv.http() as c:
        times = sorted(app_ms(c.get("/api/health")) for _ in range(20))
    assert times[len(times) // 2] <= 60, times
