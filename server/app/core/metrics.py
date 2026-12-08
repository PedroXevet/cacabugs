"""Contadores e percentis de latência (em memória)."""
from __future__ import annotations

from collections import defaultdict, deque


class Metrics:
    def __init__(self, window: int = 500) -> None:
        self.counters: dict = defaultdict(int)
        self._obs: dict = {}
        self._window = window

    def inc(self, name: str, n: int = 1) -> None:
        self.counters[name] += n

    def observe(self, name: str, value: float) -> None:
        d = self._obs.get(name)
        if d is None:
            d = self._obs[name] = deque(maxlen=self._window)
        d.append(value)

    @staticmethod
    def _pct(sorted_vals: list, p: float) -> float:
        if not sorted_vals:
            return 0.0
        i = min(len(sorted_vals) - 1, int(round(p * (len(sorted_vals) - 1))))
        return sorted_vals[i]

    def snapshot(self) -> dict:
        out: dict = dict(self.counters)
        for name, d in self._obs.items():
            vals = sorted(d)
            out[f"{name}_p50"] = round(self._pct(vals, 0.50), 1)
            out[f"{name}_p95"] = round(self._pct(vals, 0.95), 1)
            out[f"{name}_n"] = len(vals)
        return out
