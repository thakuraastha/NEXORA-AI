"""Generate the Grafana sidecar ConfigMap from the authoritative dashboard JSON.

monitoring/grafana/dashboards/nexora.json is the only hand-edited copy. Run
`python -m scripts.render_dashboard` after changing it; a unit test fails if
kubernetes/monitoring/dashboard.yaml drifts.
"""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "monitoring/grafana/dashboards/nexora.json"
TARGET = ROOT / "kubernetes/monitoring/dashboard.yaml"


def render():
    dashboard = json.loads(SOURCE.read_text())
    configmap = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "nexora-grafana-dashboard",
            "namespace": "monitoring",
            "labels": {"grafana_dashboard": "1"},
            "annotations": {"nexora.ai/generated-from": "monitoring/grafana/dashboards/nexora.json"},
        },
        "data": {"nexora.json": json.dumps(dashboard, indent=2) + "\n"},
    }
    return yaml.safe_dump(configmap, sort_keys=False)


if __name__ == "__main__":
    TARGET.write_text(render())
    print(f"Wrote {TARGET.relative_to(ROOT)} from {SOURCE.relative_to(ROOT)}")
