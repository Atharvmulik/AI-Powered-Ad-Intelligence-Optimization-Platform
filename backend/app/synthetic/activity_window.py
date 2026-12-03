"""Rolling-window activity tracking for fraud features and click-velocity rules.

The runner used to keep fraud counters in plain ``defaultdict(int)`` objects that only ever
grew, so any IP that stayed active long enough looked like a bot, and every event paid for a
full copy of every counter. ``ActivityWindow`` replaces that with counters that expire after a
configurable window and exposes the same mapping shape the feature builder already reads.

Besides the seven count maps it produces a ``velocity`` block (clicks from the same IP in the
last minute, clicks in the same session in the last few seconds, seconds since the previous
click in the session). The fraud rule layer in ``ml_inference`` consumes it.

All time arithmetic uses event timestamps, not the wall clock, so results do not depend on how
fast the generator happens to run.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from typing import Any

HISTORY_KEYS = (
    "ip_click_count",
    "ip_app_count",
    "ip_os_count",
    "ip_device_count",
    "ip_hour_count",
    "channel_count",
    "app_count",
)

CLICK_EVENT_TYPES = frozenset({"click", "conversion"})

DEFAULT_WINDOW_SECONDS = 300.0
DEFAULT_IP_VELOCITY_SECONDS = 60.0
DEFAULT_SESSION_BURST_SECONDS = 10.0

# Safety cap so a long run cannot accumulate unbounded per-session state.
_MAX_TRACKED_SESSIONS = 5_000


def _event_ts(event: Any) -> float:
    timestamp = getattr(event, "timestamp", None)
    if isinstance(timestamp, datetime):
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.timestamp()
    return datetime.now(timezone.utc).timestamp()


def _count_keys(event: Any) -> tuple[tuple[str, str], ...]:
    """Counter increments contributed by one event, as (history key, lookup key) pairs."""
    ip = str(getattr(event, "ip", "") or "0.0.0.0")
    app = str(getattr(event, "app", "") or "browser")
    os_name = str(getattr(event, "os", "") or "windows")
    device = str(getattr(event, "device", "") or "desktop")
    channel = str(getattr(event, "channel", "") or "search")
    timestamp = getattr(event, "timestamp", None)
    hour = timestamp.hour if isinstance(timestamp, datetime) else 0
    pairs = [
        ("ip_app_count", f"{ip}:{app}"),
        ("ip_os_count", f"{ip}:{os_name}"),
        ("ip_device_count", f"{ip}:{device}"),
        ("ip_hour_count", f"{ip}:{hour}"),
        ("channel_count", channel),
        ("app_count", app),
    ]
    if str(getattr(event, "event_type", "")) in CLICK_EVENT_TYPES:
        pairs.append(("ip_click_count", ip))
    return tuple(pairs)


class ActivityWindow:
    """Expiring fraud counters plus click-velocity signals.

    ``window_seconds <= 0`` disables expiry and reproduces the previous cumulative behaviour.
    """

    def __init__(
        self,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        ip_velocity_seconds: float = DEFAULT_IP_VELOCITY_SECONDS,
        session_burst_seconds: float = DEFAULT_SESSION_BURST_SECONDS,
    ) -> None:
        self.window_seconds = float(window_seconds)
        self.ip_velocity_seconds = float(ip_velocity_seconds)
        self.session_burst_seconds = float(session_burst_seconds)
        self.counters: dict[str, dict[str, int]] = {key: {} for key in HISTORY_KEYS}
        self._entries: deque[tuple[float, tuple[tuple[str, str], ...]]] = deque()
        self._ip_clicks: dict[str, deque[float]] = {}
        self._session_clicks: dict[str, deque[float]] = {}
        self._latest_ts = 0.0

    # ── read side ────────────────────────────────────────────────────────────────
    def history_for(self, event: Any) -> dict[str, Any]:
        """History mapping for scoring ``event``; does not modify any state.

        The count maps are the live counters (the event has not been recorded yet, so they
        already represent "previous" activity) and ``velocity`` includes the event itself when
        it is a click.
        """
        history: dict[str, Any] = dict(self.counters)
        history["velocity"] = self._velocity(event)
        return history

    def _velocity(self, event: Any) -> dict[str, float | int | None]:
        ts = _event_ts(event)
        is_click = str(getattr(event, "event_type", "")) in CLICK_EVENT_TYPES
        ip = str(getattr(event, "ip", "") or "0.0.0.0")
        session_id = str(getattr(event, "session_id", "") or "")

        ip_clicks = self._count_recent(self._ip_clicks.get(ip), ts, self.ip_velocity_seconds)
        session_deque = self._session_clicks.get(session_id)
        session_clicks = self._count_recent(session_deque, ts, self.session_burst_seconds)
        gap: float | None = None
        if is_click and session_deque:
            gap = max(0.0, ts - max(session_deque[-1], 0.0))
        if is_click:
            ip_clicks += 1
            session_clicks += 1
        return {
            "ip_clicks_window": int(ip_clicks),
            "session_clicks_window": int(session_clicks),
            "session_click_gap_s": gap,
            "ip_window_seconds": self.ip_velocity_seconds,
            "session_window_seconds": self.session_burst_seconds,
        }

    @staticmethod
    def _count_recent(timestamps: deque[float] | None, now_ts: float, window: float) -> int:
        if not timestamps:
            return 0
        cutoff = now_ts - window
        count = 0
        for value in reversed(timestamps):
            if value < cutoff:
                break
            count += 1
        return count

    # ── write side ───────────────────────────────────────────────────────────────
    def record(self, event: Any) -> None:
        """Add ``event`` to the window and expire anything that has aged out."""
        ts = _event_ts(event)
        self._latest_ts = max(self._latest_ts, ts)
        keys = _count_keys(event)
        for history_key, lookup_key in keys:
            counter = self.counters[history_key]
            counter[lookup_key] = counter.get(lookup_key, 0) + 1
        if self.window_seconds > 0:
            self._entries.append((ts, keys))

        if str(getattr(event, "event_type", "")) in CLICK_EVENT_TYPES:
            ip = str(getattr(event, "ip", "") or "0.0.0.0")
            self._ip_clicks.setdefault(ip, deque()).append(ts)
            session_id = str(getattr(event, "session_id", "") or "")
            if session_id:
                self._session_clicks.setdefault(session_id, deque()).append(ts)
        if str(getattr(event, "event_type", "")) == "session_end":
            self._session_clicks.pop(str(getattr(event, "session_id", "") or ""), None)

        self._expire()

    def _expire(self) -> None:
        if self.window_seconds > 0:
            cutoff = self._latest_ts - self.window_seconds
            while self._entries and self._entries[0][0] < cutoff:
                _, keys = self._entries.popleft()
                for history_key, lookup_key in keys:
                    counter = self.counters[history_key]
                    remaining = counter.get(lookup_key, 0) - 1
                    if remaining > 0:
                        counter[lookup_key] = remaining
                    else:
                        counter.pop(lookup_key, None)

        ip_cutoff = self._latest_ts - max(self.ip_velocity_seconds, self.session_burst_seconds)
        for ip in list(self._ip_clicks):
            timestamps = self._ip_clicks[ip]
            while timestamps and timestamps[0] < ip_cutoff:
                timestamps.popleft()
            if not timestamps:
                del self._ip_clicks[ip]

        if len(self._session_clicks) > _MAX_TRACKED_SESSIONS:
            oldest = sorted(self._session_clicks, key=lambda sid: self._session_clicks[sid][-1] if self._session_clicks[sid] else 0.0)
            for session_id in oldest[: len(oldest) - _MAX_TRACKED_SESSIONS]:
                del self._session_clicks[session_id]