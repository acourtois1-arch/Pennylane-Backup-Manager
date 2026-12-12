"""Cache en mémoire des réponses de consultation Pennylane."""

from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
from time import monotonic


@dataclass(frozen=True)
class Snapshot:
    body: bytes
    fetched_at: str
    expires_at: float


class ConsultationCache:
    def __init__(self, *, ttl=15 * 60, max_bytes=32 * 1024 * 1024, max_entries=32):
        self.ttl = ttl
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.size = 0
        self.snapshots = OrderedDict()
        self.pending = {}
        self.lock = Lock()

    def get(self, key, load, *, refresh=False):
        with self.lock:
            now = monotonic()
            for old_key in [k for k, item in self.snapshots.items() if item.expires_at <= now]:
                self.size -= len(self.snapshots.pop(old_key).body)
            if not refresh and key in self.snapshots:
                self.snapshots.move_to_end(key)
                return self.snapshots[key], True
            future = self.pending.get(key)
            owner = future is None
            if owner:
                future = self.pending[key] = Future()

        if not owner:
            return future.result(), True

        try:
            body = load()
            snapshot = Snapshot(body, datetime.now(timezone.utc).isoformat(), monotonic() + self.ttl)
            with self.lock:
                previous = self.snapshots.pop(key, None)
                if previous is not None:
                    self.size -= len(previous.body)
                if len(body) <= self.max_bytes:
                    self.snapshots[key] = snapshot
                    self.size += len(body)
                    while self.size > self.max_bytes or len(self.snapshots) > self.max_entries:
                        _, oldest = self.snapshots.popitem(last=False)
                        self.size -= len(oldest.body)
            future.set_result(snapshot)
            return snapshot, False
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                del self.pending[key]
