from datetime import datetime, timezone
from app.demo import demo_events
from app.models import TelemetryEvent
from app.processor import EventProcessor


def test_demo_contains_duplicate_anomaly_and_out_of_order_event():
    events = demo_events(datetime(2026, 12, 28, tzinfo=timezone.utc), "synthetic-test")
    processor = EventProcessor()
    processor.process_many([TelemetryEvent.model_validate(event) for event in events])
    stats = processor.stats()
    assert stats["processed"] == 5
    assert stats["duplicates"] == 1
    assert stats["anomalies"] >= 1
    assert stats["out_of_order"] == 1
    assert all(event["correlation_id"] == "synthetic-test" for event in events)
