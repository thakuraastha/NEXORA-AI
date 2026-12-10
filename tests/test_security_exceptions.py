"""Security exceptions are justified and expire; thresholds come from one file and cannot be weakened."""
from datetime import date
import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("exceptions_check", ROOT / "scripts/ci/exceptions_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
TODAY = date(2026, 12, 1)
WHY = "Scoped to one experiment manifest that no deployment path applies."


def entry(**overrides):
    return {"id": "KSV-0056", "paths": ["kubernetes/platform/ablation.yaml"], "statement": WHY,
            "expired_at": date(2027, 6, 1), **overrides}


def test_committed_exceptions_and_thresholds_pass_today():
    assert check.main(today=TODAY) == 0


def test_every_exception_needs_scope_justification_and_a_bounded_expiry():
    ok, count = check.check_trivy({"misconfigurations": [entry()]}, TODAY, 366)
    assert ok == [] and count == 1
    problems, _ = check.check_trivy({"misconfigurations": [
        entry(paths=[]), entry(statement="because"), entry(expired_at=None),
        entry(expired_at=date(2026, 11, 30)), entry(expired_at=date(2028, 1, 1))]}, TODAY, 366)
    assert [p.split(": ", 1)[1].split(" ")[0] for p in problems] == ["not", "no", "no", "expired", "expiry"]


def test_an_exception_stops_passing_the_day_after_it_expires():
    assert check.check_trivy({"misconfigurations": [entry()]}, date(2027, 6, 1), 366)[0] == []
    assert check.check_trivy({"misconfigurations": [entry()]}, date(2027, 6, 2), 366)[0]


def test_gitleaks_fingerprints_need_a_dated_justification_on_the_line_before():
    good = "# expires: 2027-06-01 | PromQL label expression in a metrics query, not a credential\nabc:file.py:rule:1\n"
    assert check.check_gitleaks(good, TODAY, 366) == ([], 1)
    assert check.check_gitleaks("abc:file.py:rule:1\n", TODAY, 366)[0]
    assert check.check_gitleaks(good.replace("2027-06-01", "2026-01-01"), TODAY, 366)[0]


def test_thresholds_can_be_made_stricter_but_never_weaker():
    assert check.check_policy({"TRIVY_SEVERITY": "MEDIUM,HIGH,CRITICAL", "BANDIT_SEVERITY": "medium",
                               "EXCEPTION_MAX_DAYS": "180"}) == []
    assert check.check_policy({"TRIVY_SEVERITY": "CRITICAL", "BANDIT_SEVERITY": "high", "EXCEPTION_MAX_DAYS": "366"})
    assert check.check_policy({"TRIVY_SEVERITY": "HIGH,CRITICAL", "BANDIT_SEVERITY": "none", "EXCEPTION_MAX_DAYS": "366"})
    assert check.check_policy({"TRIVY_SEVERITY": "HIGH,CRITICAL", "BANDIT_SEVERITY": "high", "EXCEPTION_MAX_DAYS": "5000"})


def test_no_scanner_hardcodes_its_threshold():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    cloud = (ROOT / "deploy/gcp/cloudbuild.yaml").read_text()
    assert "HIGH,CRITICAL" not in ci and "-lll" not in ci and ci.count('"$TRIVY_SEVERITY"') == 4
    assert ci.count("security-policy.env") == 2 and "exceptions_check.py" in ci
    assert "HIGH,CRITICAL" not in cloud and ". /workspace/security-policy.env" in cloud
    jobs = yaml.safe_load(ci)["jobs"]
    for name in ("verify", "platform-security"):
        steps = [s.get("run", "") for s in jobs[name]["steps"]]
        assert any("security-policy.env" in s for s in steps), name
    # Standalone generated-app repositories receive the same thresholds file with the CI workflow.
    assert '"security-policy.env"' in (ROOT / "backend/services/github_service.py").read_text()


def test_exception_files_have_an_owner():
    owners = (ROOT / ".github/CODEOWNERS").read_text()
    for path in (".trivyignore.yaml", ".gitleaksignore", "security-policy.env", "kubernetes/security/"):
        assert path + " @" in owners
