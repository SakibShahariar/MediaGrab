"""Conservative, in-memory per-host tuning for parallel HTTP downloads.

The user's configured connection count remains a hard ceiling. New hosts start
with that setting; later transfers reuse the best measured count within the
current ceiling. The in-transfer adaptive controller performs live worker
admission trials. No hostnames or measurements are persisted to disk.
"""

from __future__ import annotations

import math
import threading
import time


class HostConnectionTuner:
    """Learn a useful connection count per origin without exceeding user limits."""

    def __init__(self, *, smoothing: float = 0.35) -> None:
        if not 0 < smoothing <= 1:
            raise ValueError("smoothing must be in (0, 1]")
        self._smoothing = smoothing
        self._lock = threading.Lock()
        self._samples: dict[str, dict[int, float]] = {}
        self._overload_until: dict[str, float] = {}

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
            cooldown_until = self._overload_until.get(host, 0.0)
            if cooldown_until > time.monotonic():
                return 1
            if cooldown_until:
                self._overload_until.pop(host, None)
            samples = self._samples.get(host, {})
            # Do not spend a later download probing unmeasured lower counts.
            # The in-transfer adaptive controller already probes worker counts
            # against live throughput; reuse its best measured result instead.
            eligible = {
                count: rate for count, rate in samples.items()
                if count in candidates
            }
            if not eligible:
                return max_connections
            return max(eligible, key=eligible.get)

    def has_measurement(self, host: str, max_connections: int) -> bool:
        """Whether a reusable measurement exists within the current user cap."""
        if not host:
            raise ValueError("host must not be empty")
        if isinstance(max_connections, bool) or not isinstance(max_connections, int) or not 1 <= max_connections <= 16:
            raise ValueError("max_connections must be between 1 and 16")
        candidates = set(self._candidates(max_connections))
        with self._lock:
            return any(
                count in candidates
                for count in self._samples.get(host, {})
            )

    def observe(self, host: str, connections: int, bytes_per_second: float) -> None:
        """Record a completed transfer's measured throughput."""
        if not host:
            raise ValueError("host must not be empty")
        if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= 16:
            raise ValueError("connections must be between 1 and 16")
        if not math.isfinite(bytes_per_second) or bytes_per_second <= 0:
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

    def report_overload(self, host: str, *, cooldown: float = 30.0) -> None:
        """Temporarily limit the next transfer to one request after 429/503.

        The cooldown is shared by transfers to the same origin, preventing a
        second task from immediately repeating a request pattern the server
        has just rejected. A later successful transfer can relearn its limit.
        """
        if not host:
            raise ValueError("host must not be empty")
        if not math.isfinite(cooldown) or cooldown <= 0:
            raise ValueError("cooldown must be a positive finite number")
        until = time.monotonic() + cooldown
        with self._lock:
            self._overload_until[host] = max(self._overload_until.get(host, 0.0), until)

    def clear(self) -> None:
        """Clear learned data; primarily useful for isolated tests."""
        with self._lock:
            self._samples.clear()
            self._overload_until.clear()



class AdaptiveConcurrencyController:
    """Probe one additional worker at a time using sustained throughput samples.

    The configured maximum is always a hard ceiling. Each probe is retained
    only when it improves throughput by the configured margin; otherwise the
    controller returns to the previous worker count.
    """

    def __init__(
        self,
        max_connections: int,
        *,
        initial_connections: int = 2,
        improvement: float = 0.08,
        regression: float = 0.15,
        min_sample_bytes: int = 256 * 1024,
    ) -> None:
        if isinstance(max_connections, bool) or not isinstance(max_connections, int) or not 1 <= max_connections <= 16:
            raise ValueError("max_connections must be between 1 and 16")
        if isinstance(initial_connections, bool) or not isinstance(initial_connections, int) or not 1 <= initial_connections <= max_connections:
            raise ValueError("initial_connections must be between 1 and max_connections")
        if not 0 < improvement < 1 or not 0 < regression < 1:
            raise ValueError("improvement and regression must be in (0, 1)")
        if isinstance(min_sample_bytes, bool) or not isinstance(min_sample_bytes, int) or min_sample_bytes < 1:
            raise ValueError("min_sample_bytes must be a positive integer")
        self.max_connections = max_connections
        self.active_connections = initial_connections
        self.best_connections = initial_connections
        self.best_bytes_per_second: float | None = None
        self.improvement = improvement
        self.regression = regression
        self.min_sample_bytes = min_sample_bytes
        self._baseline: float | None = None
        self._probe_from: int | None = None
        self._probing = False
        self._lock = threading.Lock()

    def observe(
        self,
        bytes_per_second: float,
        sample_bytes: int,
        *,
        overloaded: bool = False,
    ) -> int:
        """Return the worker-slot limit after a sufficiently large sample."""
        if not overloaded and (
            sample_bytes < self.min_sample_bytes
            or not math.isfinite(bytes_per_second)
            or bytes_per_second <= 0
        ):
            return self.active_connections
        with self._lock:
            if overloaded:
                self.active_connections = max(1, self.active_connections - 1)
                self.best_connections = min(self.best_connections, self.active_connections)
                self.best_bytes_per_second = None
                self._baseline = None
                self._probe_from = None
                self._probing = False
                return self.active_connections

            rate = float(bytes_per_second)
            if self._baseline is None:
                self._baseline = rate
                if self.best_bytes_per_second is None:
                    self.best_bytes_per_second = rate
                    self.best_connections = self.active_connections
                if self.active_connections < self.max_connections:
                    self._probe_from = self.active_connections
                    self.active_connections += 1
                    self._probing = True
                return self.active_connections

            if self._probing:
                if rate >= self._baseline * (1.0 + self.improvement):
                    self.best_connections = self.active_connections
                    self.best_bytes_per_second = rate
                    self._baseline = rate
                    self._probing = False
                    self._probe_from = None
                    if self.active_connections < self.max_connections:
                        self._probe_from = self.active_connections
                        self.active_connections += 1
                        self._probing = True
                else:
                    # Extra parallelism did not earn its keep; stop ramping for
                    # this transfer rather than oscillating around noisy rates.
                    self.active_connections = self._probe_from or self.active_connections
                    self._probing = False
                    self._probe_from = None
                    self._baseline = rate
                return self.active_connections

            if rate <= self._baseline * (1.0 - self.regression):
                self.active_connections = max(1, self.active_connections - 1)
                self._baseline = rate
            else:
                self._baseline = max(self._baseline, rate)
            return self.active_connections
