"""Security exceptions and thresholds are reviewed, justified, time-limited and never weaker than the floor.

* .trivyignore.yaml: every entry names an id, the paths it covers, a justification (statement) and an
  expiry (expired_at) no later than EXCEPTION_MAX_DAYS from today. An expired entry fails CI (Trivy also
  stops honouring it), so an exception can never silently become permanent.
* .gitleaksignore: every fingerprint is directly preceded by "# expires: YYYY-MM-DD | <justification>".
* security-policy.env: Trivy blocks at least HIGH and CRITICAL; Bandit blocks at least high severity.
Authorization: these files change only through a reviewed pull request (CODEOWNERS).
Prints one JSON line; exit 1 on any violation.
"""
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
SEVERITIES = ["UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
BANDIT = ["all", "low", "medium", "high"]


def policy(text):
    return dict(line.split("=", 1) for line in text.splitlines() if line.strip() and not line.startswith("#"))


def check_policy(values):
    problems = []
    severity = set(values.get("TRIVY_SEVERITY", "").split(","))
    unknown = severity - set(SEVERITIES)
    if unknown or not {"HIGH", "CRITICAL"} <= severity:
        problems.append(f"TRIVY_SEVERITY must include HIGH and CRITICAL (got {values.get('TRIVY_SEVERITY')!r})")
    if values.get("BANDIT_SEVERITY") not in BANDIT:
        problems.append(f"BANDIT_SEVERITY must be one of {BANDIT} (got {values.get('BANDIT_SEVERITY')!r})")
    if not values.get("EXCEPTION_MAX_DAYS", "").isdigit() or not 1 <= int(values["EXCEPTION_MAX_DAYS"]) <= 366:
        problems.append("EXCEPTION_MAX_DAYS must be 1-366")
    return problems


def check_trivy(document, today, max_days):
    problems, count = [], 0
    for kind, entries in (document or {}).items():
        for entry in entries or []:
            count += 1
            name = f"{kind}/{entry.get('id', '?')}"
            if not entry.get("id"):
                problems.append(f"{name}: no id")
            if kind != "vulnerabilities" and not entry.get("paths"):
                problems.append(f"{name}: not scoped to paths")
            if len(str(entry.get("statement", "")).strip()) < 30:
                problems.append(f"{name}: no justification (statement)")
            expiry = entry.get("expired_at")
            if not isinstance(expiry, date):
                problems.append(f"{name}: no expiry (expired_at: YYYY-MM-DD)")
            elif expiry < today:
                problems.append(f"{name}: expired on {expiry}; re-review it or fix the finding")
            elif expiry > today + timedelta(days=max_days):
                problems.append(f"{name}: expiry {expiry} is more than {max_days} days away")
    return problems, count


def check_gitleaks(text, today, max_days):
    problems, count, previous = [], 0, ""
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            count += 1
            match = re.match(r"# expires: (\d{4}-\d{2}-\d{2}) \| (.{30,})", previous)
            if not match:
                problems.append(f"{line[:60]}: needs '# expires: YYYY-MM-DD | justification' on the line before")
            else:
                expiry = date.fromisoformat(match.group(1))
                if expiry < today:
                    problems.append(f"{line[:60]}: expired on {expiry}")
                elif expiry > today + timedelta(days=max_days):
                    problems.append(f"{line[:60]}: expiry {expiry} is more than {max_days} days away")
        previous = line
    return problems, count


def main(today=None):
    today = today or date.today()
    values = policy((ROOT / "security-policy.env").read_text())
    problems = check_policy(values)
    max_days = int(values["EXCEPTION_MAX_DAYS"]) if not problems else 366
    trivy, trivy_count = check_trivy(yaml.safe_load((ROOT / ".trivyignore.yaml").read_text()), today, max_days)
    leaks, leak_count = check_gitleaks((ROOT / ".gitleaksignore").read_text(), today, max_days)
    problems += trivy + leaks
    print(json.dumps({"exceptions": {"trivy": trivy_count, "gitleaks": leak_count},
                      "thresholds": {k: values.get(k) for k in ("TRIVY_SEVERITY", "BANDIT_SEVERITY")},
                      "problems": problems}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
