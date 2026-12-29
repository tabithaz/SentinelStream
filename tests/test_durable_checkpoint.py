from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main
from app.durable import DurableEventProcessor, StorageUnavailable
from app.models import TelemetryEvent
from app.processor import EventProcessor


def event(value=50, second=1):
    return TelemetryEvent(source="demo", metric="temperature", value=value,
                          timestamp=datetime(2026, 12, 28, 10, 0, second, tzinfo=timezone.utc))


def test_restart_preserves_history_order_dedup_and_idempotency(tmp_path):
    path = tmp_path / "state.db"
    first = DurableEventProcessor(path)
    batch = [event(80, 2), event(150, 1)]
    original, replayed = first.process_many_idempotent(batch, "batch-1")
    assert not replayed
    first.replace_thresholds({"temperature": (0, 75)}, 1, "new threshold")
    before = first.stats()
    second = DurableEventProcessor(path)
    assert second.stats() == before
    assert second.threshold_configuration()["version"] == 2
    assert second.threshold_history()[0]["reason"] == "new threshold"
    existing, replayed = second.process_many_idempotent(batch, "batch-1")
    assert replayed and existing == original
    assert second.process(batch[0])["duplicate"]
    assert second.process(event(80, 0))["out_of_order"]
    assert second.stats()["processed"] == 3
    assert len(second.recent_events()) == 3


def test_storage_failure_rolls_back_all_changes(tmp_path, monkeypatch):
    engine = DurableEventProcessor(tmp_path / "state.db")
    before = engine.stats()
    def fail(*_):
        raise StorageUnavailable("test failure")
    monkeypatch.setattr(engine._store, "save", fail)
    with pytest.raises(StorageUnavailable):
        engine.process_many_idempotent([event(), event(70, 2)], "failed")
    assert engine.stats() == before
    assert engine.recent_events() == []
    assert not engine._event_keys
    assert not engine._idempotency_results


def test_conflicting_writer_fails_and_api_returns_unavailable(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    first = DurableEventProcessor(path)
    stale = DurableEventProcessor(path)
    first.process(event())
    assert not stale.storage_ready()
    monkeypatch.setattr(main, "processor", stale)
    client = TestClient(main.app)
    response = client.post("/events", json=event(70, 2).model_dump(mode="json"))
    assert response.status_code == 503
    assert response.json() == {"detail":"durable checkpoint unavailable"}
    assert stale.stats()["processed"] == 0
    assert client.get("/ready").status_code == 503
    assert DurableEventProcessor(path).stats()["processed"] == 1


def test_environment_and_capacity_configuration(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    monkeypatch.setenv("SENTINELSTREAM_STATE_DB", str(path))
    monkeypatch.setenv("SENTINELSTREAM_HISTORY_SIZE", "2")
    engine = EventProcessor.from_environment()
    assert isinstance(engine, DurableEventProcessor)
    engine.process_many([event(1, 1), event(2, 2), event(3, 3)])
    assert len(EventProcessor.from_environment().recent_events()) == 2
    monkeypatch.setenv("SENTINELSTREAM_HISTORY_SIZE", "3")
    with pytest.raises(StorageUnavailable):
        EventProcessor.from_environment()
