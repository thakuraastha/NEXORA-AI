"""One registry for supported Streamlit pages, groups and stable legacy URLs."""
GROUPS = {
    "Development": ("code", [
        ("1_Overview", "Projects", "Overview"), ("2_AI_Generator", "Create app", "AI_Generator"),
        ("3_AST_Review", "Code review", "AST_Review"), ("15_Assistant", "Developer assistant", "Assistant")]),
    "CI/CD": ("account_tree", [
        ("11_GitHub_Workspace", "GitHub workspace", "GitHub_Workspace"),
        ("16_Pipelines", "Pipelines", "Pipelines"), ("4_CI_CD", "Releases", "CI_CD")]),
    "Infrastructure": ("dns", [
        ("5_Kubernetes", "Deployments", "Kubernetes"), ("17_GitOps", "GitOps", "GitOps"),
        ("18_Rollouts", "Rollouts", "Rollouts"), ("19_Terraform", "Terraform", "Terraform")]),
    "Security": ("shield", [
        ("20_Security", "Security scans", "Security"), ("21_Vulnerabilities", "Vulnerabilities", "Vulnerabilities"),
        ("22_Policies", "Policies", "Policies")]),
    "Observability": ("monitoring", [
        ("6_Monitoring", "Monitoring", "Monitoring"), ("14_Operations", "Watchdog", "Operations"),
        ("23_Logs", "Logs & alerts", "Logs")]),
    "Reliability": ("health_and_safety", [
        ("12_Incident_Memory", "Incidents", "Incident_Memory"), ("7_AI_Diagnostics", "Troubleshoot", "AI_Diagnostics"),
        ("8_Rollback_History", "Recovery", "Rollback_History"), ("24_Chaos", "Chaos engineering", "Chaos"),
        ("13_Self_Healing", "Self-healing", "Self_Healing")]),
    "Intelligence": ("psychology", [
        ("25_Knowledge", "Knowledge base", "Knowledge"), ("26_Benchmarks", "Benchmarks", "Benchmarks"),
        ("27_Models", "AI models", "Models")]),
    "Administration": ("settings", [
        ("9_Workspace_Operations", "Workspace tools", "Workspace_Operations"),
        ("28_Audit", "Audit logs", "Audit"), ("29_Configuration", "Configuration", "Configuration"),
        ("30_Account", "Account", "Account")]),
}


# What a registered workspace account (not the platform) can use: its own projects, generation, review, GitHub
# and account. Platform pages answer 403 for such accounts, so their menu hides them (multi-tenant Phase 1).
WORKSPACE_PAGES = {"1_Overview", "2_AI_Generator", "3_AST_Review", "15_Assistant", "11_GitHub_Workspace",
                   "20_Security", "26_Benchmarks", "27_Models", "30_Account"}


def visible(name, platform=True):
    return platform or name in WORKSPACE_PAGES


def entries():
    return [(group, name, title, url) for group, (_, pages) in GROUPS.items() for name, title, url in pages]
