"""Generate a synthetic incident through the existing HTTP ingestion API."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from urllib.request import Request, urlopen
from uuid import uuid4


def demo_events(now=None, incident=None):
    now = now or datetime.now(timezone.utc)
    incident = incident or "synthetic-" + uuid4().hex[:12]
    def event(source, metric, value, seconds_ago):
        return dict(source=source, metric=metric, value=value,
                    correlation_id=incident,
                    timestamp=(now - timedelta(seconds=seconds_ago)).isoformat())
    nominal = event("demo-sensor-a", "temperature", 72, 8)
    return [
        nominal,
        event("demo-sensor-a", "temperature", 145, 4),
        event("demo-sensor-a", "temperature", 78, 6),  # out of order
        nominal.copy(),  # exact duplicate
        event("demo-sensor-b", "pressure", 85, 3),
        event("demo-sensor-b", "pressure", 90, 1),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    events = demo_events()
    headers = {"Content-Type": "application/json"}
    key = os.getenv("SENTINELSTREAM_API_KEY")
    if key:
        headers["X-API-Key"] = key
    request = Request(args.url.rstrip("/") + "/events/batch",
                      data=json.dumps(events).encode(), headers=headers)
    with urlopen(request, timeout=10) as response:
        print(json.dumps(json.load(response), indent=2))
    print("Synthetic correlation ID:", events[0]["correlation_id"])
    print("Open the local dashboard or GET /events/stats to inspect results.")


if __name__ == "__main__":
    main()
