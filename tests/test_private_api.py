from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_private_api_fails_closed(monkeypatch):
    monkeypatch.setenv("SENTINELSTREAM_PRIVATE_API", "1")
    monkeypatch.delenv("SENTINELSTREAM_API_KEY", raising=False)
    assert client.get("/events/stats").status_code == 503
    monkeypatch.setenv("SENTINELSTREAM_API_KEY", "x" * 32)
    assert client.get("/health").status_code == 200
    assert client.get("/dashboard").status_code == 200
    assert client.get("/events/stats").status_code == 401
    assert client.get("/events/stats", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/events/stats", headers={"X-API-Key": "x" * 32}).status_code == 200
    assert client.get("/docs").status_code == 401


def test_invalid_private_mode_fails_closed(monkeypatch):
    monkeypatch.setenv("SENTINELSTREAM_PRIVATE_API", "typo")
    assert client.get("/events/stats").status_code == 503
