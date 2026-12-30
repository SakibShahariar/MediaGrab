"""Conservative, in-memory per-host tuning for parallel HTTP downloads.

The user's configured connection count remains a hard ceiling. New hosts start
with that setting; later transfers probe lower counts and retain the setting
that produced the best observed throughput. No hostnames or measurements are
persisted to disk.
"""

from __future__ import annotations

import threading


class HostConnectionTuner:
    """Learn a useful connection count per origin without exceeding user limits."""

    def __init__(self, *, smoothing: float = 0.35) -> None:
        if not 0 < smoothing <= 1:
            raise ValueError("smoothing must be in (0, 1]")
        self._smoothing = smoothing
        self._lock = threading.Lock()
        self._samples: dict[str, dict[int, float]] = {}

    @staticmethod
    def _candidates(max_connections: int) -> list[int]:
        values = [1]
        value = 2
        while value < max_connections:
            values.append(value)
            value *= 2
        if max_connections > 1:
            values.append(max_connections)
        return values

    def select(self, host: str, max_connections: int) -> int:
        """Return the next safe trial or the best measured count under the cap."""
        if not host:
            raise ValueError("host must not be empty")
        if isinstance(max_connections, bool) or not isinstance(max_connections, int) or not 1 <= max_connections <= 16:
            raise ValueError("max_connections must be between 1 and 16")

        candidates = self._candidates(max_connections)
        with self._lock:
            samples = self._samples.get(host, {})
            # First establish a baseline at the user's configured maximum.
            if max_connections not in samples:
                return max_connections
            # Probe lower counts one at a time. This detects servers where
            # parallel requests add overhead instead of increasing throughput.
            for candidate in reversed(candidates[:-1]):
                if candidate not in samples:
                    return candidate
            eligible = {count: rate for count, rate in samples.items() if count in candidates}
            if not eligible:
                return max_connections
            return max(eligible, key=eligible.get)

    def observe(self, host: str, connections: int, bytes_per_second: float) -> None:
        """Record a completed transfer's measured throughput."""
        if not host:
            raise ValueError("host must not be empty")
        if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= 16:
            raise ValueError("connections must be between 1 and 16")
        if bytes_per_second <= 0:
            return
        with self._lock:
            samples = self._samples.setdefault(host, {})
            previous = samples.get(connections)
            if previous is None:
                samples[connections] = float(bytes_per_second)
            else:
                samples[connections] = (
                    previous + self._smoothing * (bytes_per_second - previous)
                )

    def clear(self) -> None:
        """Clear learned data; primarily useful for isolated tests."""
        with self._lock:
            self._samples.clear()
