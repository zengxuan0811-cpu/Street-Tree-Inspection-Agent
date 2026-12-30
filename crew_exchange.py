"""Short-lived, per-crew task links and status summaries on one app instance."""

import io
import json
from dataclasses import dataclass, field
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

import qrcode

from dispatch import RECENT_STATES
from patrol_progress import station_receipts


LINK_HOURS = 6


@dataclass
class CrewLink:
    package: str
    roads: frozenset
    expires: float
    owner: str | None = None
    progress: dict = field(default_factory=dict)


class CrewExchange:
    def __init__(self, ttl=LINK_HOURS * 3600, limit=150, clock=monotonic):
        self._links = {}
        self._lock = Lock()
        self._ttl = ttl
        self._limit = limit
        self._clock = clock

    @staticmethod
    def roads(package):
        return frozenset(stop["id"] for stop in json.loads(package)["crew"]["stops"])

    def _active(self, token):
        entry = self._links.get(token)
        if entry and entry.expires <= self._clock():
            del self._links[token]
            return None
        return entry

    def create(self, package, owner=None):
        with self._lock:
            now = self._clock()
            self._links = {key: entry for key, entry in self._links.items() if entry.expires > now}
            if len(self._links) >= self._limit:
                raise ValueError("接单码暂时达到容量上限，可下载班组交接文件。")
            token = token_urlsafe(24)
            self._links[token] = CrewLink(package, self.roads(package), now + self._ttl, owner=owner)
            return token

    def read(self, token):
        with self._lock:
            entry = self._active(token)
            if not entry:
                return None
            return entry.package, station_receipts((), (), entry.progress.values())

    def reports(self, token):
        with self._lock:
            entry = self._active(token)
            return [row.copy() for row in entry.progress.values()] if entry else []

    def update(self, token, package):
        with self._lock:
            entry = self._active(token)
            if entry:
                entry.package = package
                entry.roads = self.roads(package)

    def record(self, token, road_id, status, timestamp, photo_count, tree_id=""):
        with self._lock:
            entry = self._active(token)
            if not entry or road_id not in entry.roads or status not in RECENT_STATES:
                return False
            entry.progress[road_id, tree_id] = {"road_id": road_id, "tree_id": tree_id,
                                                 "status": status, "time": timestamp, "photo_count": photo_count}
            return True

    def report_owner(self, token, road_id):
        with self._lock:
            entry = self._active(token)
            return entry.owner if entry and road_id in entry.roads else None

    def revoke(self, token):
        with self._lock:
            self._links.pop(token, None)


def qr_image(url):
    image = qrcode.make(url, border=4, box_size=6)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
