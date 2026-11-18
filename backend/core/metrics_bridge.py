"""Optional local-backend metrics bridge. Freshness must be alerted on: retained samples are not liveness."""

import logging
import threading
from prometheus_client import REGISTRY, push_to_gateway
from backend.core.config import settings


def start_bridge():
    stop = threading.Event()
    gateway = settings().metrics_pushgateway_url
    if not gateway:
        return stop

    def loop():
        while not stop.is_set():
            try:
                push_to_gateway(gateway, job="nexora-backend", registry=REGISTRY, timeout=5)
            except Exception:
                logging.getLogger("nexora.metrics").warning("Metrics bridge unavailable")
            stop.wait(15)

    threading.Thread(target=loop, daemon=True, name="nexora-metrics").start()
    return stop
