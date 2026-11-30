"""Bounded failure handling shared by the watchdog, AI calls and recovery actions.

* CircuitBreaker: after `threshold` consecutive failures the circuit opens and calls fail fast for
  `cooldown` seconds; one trial call is then allowed (half-open). A success closes it again.
* retry: bounded attempts with exponential backoff and full jitter, only for exceptions the caller
  declares transient. A failed assertion, a security rejection or an unknown error is never retried.
"""
import random
import threading
import time

from prometheus_client import Counter, Gauge

STATE = Gauge("nexora_circuit_open", "1 while a circuit breaker is open (calls fail fast)", ["circuit"])
TRIPS = Counter("nexora_circuit_trips_total", "Times a circuit breaker opened", ["circuit"])
RETRIES = Counter("nexora_retries_total", "Bounded retries of transient failures", ["operation", "outcome"])


class CircuitOpen(RuntimeError):
    """The dependency failed repeatedly; calls are refused until the cool-down ends."""


class CircuitBreaker:
    def __init__(self, name, threshold=3, cooldown=120, clock=time.monotonic):
        self.name, self.threshold, self.cooldown, self.clock = name, threshold, cooldown, clock
        self.failures, self.opened_at = 0, None
        self.lock = threading.Lock()
        STATE.labels(name).set(0)

    @property
    def is_open(self):
        with self.lock:
            return self.opened_at is not None and self.clock() - self.opened_at < self.cooldown

    def state(self):
        with self.lock:
            if self.opened_at is None:
                return "closed"
            return "open" if self.clock() - self.opened_at < self.cooldown else "half_open"

    def before(self):
        if self.is_open:
            raise CircuitOpen(f"{self.name} circuit open after {self.failures} consecutive failures; retry after cool-down")

    def success(self):
        with self.lock:
            self.failures, self.opened_at = 0, None
        STATE.labels(self.name).set(0)

    def failure(self):
        with self.lock:
            self.failures += 1
            tripped = self.failures >= self.threshold and (self.opened_at is None or self.clock() - self.opened_at >= self.cooldown)
            if tripped:
                self.opened_at = self.clock()
        if tripped:
            STATE.labels(self.name).set(1)
            TRIPS.labels(self.name).inc()

    def call(self, fn, counts=lambda exc: True):
        """Run fn through the breaker; only exceptions for which counts(exc) is true count as failures."""
        self.before()
        try:
            result = fn()
        except Exception as exc:
            if counts(exc):
                self.failure()
            raise
        self.success()
        return result


def retry(fn, *, operation, transient, attempts=3, base=1.0, cap=30.0, sleep=time.sleep):
    """Call fn up to `attempts` times, backing off exponentially (with jitter) on transient errors only."""
    for attempt in range(1, attempts + 1):
        try:
            result = fn()
            RETRIES.labels(operation, "succeeded" if attempt > 1 else "first_try").inc()
            return result
        except Exception as exc:
            if not transient(exc) or attempt == attempts:
                RETRIES.labels(operation, "gave_up" if transient(exc) else "not_transient").inc()
                raise
            sleep(random.uniform(0, min(cap, base * 2 ** (attempt - 1))))
