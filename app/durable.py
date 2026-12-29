"""Optional SQLite checkpoints for a single SentinelStream process.

A checkpoint includes the bounded event history, exact counters, ordering state,
deduplication, producer retry responses, and threshold configuration. The
checkpoint and its revision commit atomically; no pickle or external service.
"""
from collections import OrderedDict, defaultdict, deque
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from app.processor import EventProcessor

SCHEMA_VERSION = 1
MAX_CHECKPOINT_BYTES = 64 * 1024 * 1024
COUNTERS = (
    "_processed", "_anomalies", "_duplicates", "_out_of_order",
    "_metric_overflow_events", "_metric_overflow_anomalies",
    "_source_overflow_events", "_source_overflow_anomalies", "_source_overflow_out_of_order",
)
AGGREGATES = (
    "_metric_counts", "_metric_anomalies", "_source_counts",
    "_source_anomalies", "_source_out_of_order",
)


class StorageUnavailable(RuntimeError):
    """The checkpoint cannot safely be committed or the writer revision is stale."""


class CheckpointStore:
    def __init__(self, filename):
        self.path = str(Path(filename).expanduser().resolve())
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS processor_checkpoint ("
                "id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, "
                "state TEXT NOT NULL)"
            )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def load(self):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT revision, state FROM processor_checkpoint WHERE id=1"
            ).fetchone()
        return row or (0, None)

    def revision(self):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT revision FROM processor_checkpoint WHERE id=1"
            ).fetchone()
        return row[0] if row else 0

    def save(self, revision, state):
        if len(state.encode("utf-8")) > MAX_CHECKPOINT_BYTES:
            raise StorageUnavailable("checkpoint size limit exceeded")
        try:
            with self._connect() as connection:
                if revision == 0:
                    update = connection.execute(
                        "INSERT OR IGNORE INTO processor_checkpoint VALUES(1,1,?)", (state,)
                    )
                else:
                    update = connection.execute(
                        "UPDATE processor_checkpoint SET revision=revision+1,state=? "
                        "WHERE id=1 AND revision=?", (state, revision)
                    )
                if update.rowcount != 1:
                    raise StorageUnavailable("another writer changed checkpoint revision")
        except sqlite3.Error as error:
            raise StorageUnavailable("checkpoint write failed") from error
        return revision + 1


class DurableEventProcessor(EventProcessor):
    def __init__(self, filename, **kwargs):
        super().__init__(**kwargs)
        self._store = CheckpointStore(filename)
        self._depth = 0
        self._revision, encoded = self._store.load()
        if encoded is None:
            self._revision = self._store.save(self._revision, self._encode())
        else:
            self._restore(encoded)

    def _limits(self):
        return dict(history=self._recent_events.maxlen,
                    deduplication=self._deduplication_size, idempotency=self._idempotency_size,
                    metrics=self._metric_cardinality_limit, sources=self._source_cardinality_limit,
                    streams=self._stream_cardinality_limit, threshold_history=self._threshold_history.maxlen)

    def _encode(self):
        state = {
            "schema": SCHEMA_VERSION,
            "limits": self._limits(),
            "counters": {name: getattr(self, name) for name in COUNTERS},
            "aggregates": {name: dict(getattr(self, name)) for name in AGGREGATES},
            "thresholds": self._thresholds,
            "threshold_version": self._threshold_version,
            "threshold_history": list(self._threshold_history),
            "recent_events": list(self._recent_events),
            "event_keys": list(self._event_keys),
            "latest_timestamps": [[list(key), stamp.isoformat()]
                                  for key, stamp in self._latest_timestamps.items()],
            "idempotency": list(self._idempotency_results.items()),
        }
        return json.dumps(state, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    def _restore(self, encoded):
        state = json.loads(encoded)
        if state.get("schema") != SCHEMA_VERSION:
            raise StorageUnavailable("unsupported checkpoint schema version")
        if state.get("limits") != self._limits():
            raise StorageUnavailable("checkpoint capacity configuration differs; use the original limits")
        for name in COUNTERS:
            setattr(self, name, state["counters"][name])
        for name in AGGREGATES:
            setattr(self, name, defaultdict(int, state["aggregates"][name]))
        self._thresholds = {key: tuple(bounds) for key, bounds in state["thresholds"].items()}
        self._threshold_version = state["threshold_version"]
        self._threshold_history = deque(state["threshold_history"], maxlen=self._threshold_history.maxlen)
        self._recent_events = deque(state["recent_events"], maxlen=self._recent_events.maxlen)
        self._event_keys = deque(tuple(key) for key in state["event_keys"])
        self._event_key_set = set(self._event_keys)
        self._latest_timestamps = OrderedDict(
            (tuple(key), datetime.fromisoformat(stamp)) for key, stamp in state["latest_timestamps"]
        )
        self._idempotency_results = OrderedDict(
            (key, (tuple(tuple(event) for event in fingerprint), result))
            for key, (fingerprint, result) in state["idempotency"]
        )

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._depth:
                yield
                return
            before = self._encode()
            self._depth += 1
            try:
                yield
                after = self._encode()
                # Even a read-like idempotent retry can change LRU recency.
                if after != before:
                    self._revision = self._store.save(self._revision, after)
                elif not self.storage_ready():
                    raise StorageUnavailable("checkpoint writer revision is stale")
            except BaseException:
                self._restore(before)
                raise
            finally:
                self._depth -= 1

    def storage_ready(self):
        with self._lock:
            try:
                return self._store.revision() == self._revision
            except sqlite3.Error:
                return False

    def process(self, event):
        with self._transaction():
            return super().process(event)

    def process_many(self, events):
        with self._transaction():
            return super().process_many(events)

    def process_idempotent(self, event, idempotency_key):
        with self._transaction():
            return super().process_idempotent(event, idempotency_key)

    def process_many_idempotent(self, events, idempotency_key):
        with self._transaction():
            return super().process_many_idempotent(events, idempotency_key)

    def replace_thresholds(self, thresholds, expected_version, reason=None):
        with self._transaction():
            return super().replace_thresholds(thresholds, expected_version, reason)
