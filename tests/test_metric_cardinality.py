from fastapi.testclient import TestClient
from app import main
from app.models import TelemetryEvent
from app.processor import EventProcessor


def event(metric, value=100):
    return TelemetryEvent(source="sensor", metric=metric, value=value,
                          timestamp="2026-10-06T20:00:00Z")


def test_metric_cardinality_is_bounded_and_overflow_visible(monkeypatch):
    processor = EventProcessor(metric_cardinality_limit=1, thresholds={"pressure": (0, 10)})
    processor.process(event("temperature"))
    processor.process(event("pressure"))
    processor.process(event("voltage"))
    processor.process(event("temperature", 101))
    stats = processor.stats()
    assert stats["processed"] == 4
    assert stats["anomalies"] == 1
    assert list(stats["metrics"]) == ["temperature"]
    assert stats["metrics"]["temperature"]["processed"] == 2
    assert stats["cardinality"]["metric_overflow_events"] == 2
    assert stats["cardinality"]["metric_overflow_anomalies"] == 1
    assert [item["metric"] for item in processor.ranked_metrics()] == ["temperature"]
    monkeypatch.setattr(main, "processor", processor)
    client = TestClient(main.app)
    ready = client.get("/ready")
    assert ready.status_code == 503
    assert ready.json()["checks"]["metrics"]["ready"] is False
    assert "sentinelstream_metric_overflow_events_total 2" in client.get("/metrics").text


def test_metric_limit_from_environment(monkeypatch):
    monkeypatch.setenv("SENTINELSTREAM_METRIC_CARDINALITY_LIMIT", "2")
    assert EventProcessor.from_environment().stats()["cardinality"]["metric_limit"] == 2
