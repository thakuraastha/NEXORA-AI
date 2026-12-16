from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update, delete
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.core.security import admin, content_hash, operator_required
from backend.models.tables import Project, CodeReview, PipelineRun, Deployment, Diagnosis
from backend.schemas.requests import ProjectCreate, ProjectUpdate, ApproveRequest

router = APIRouter(prefix="/api/projects", tags=["Projects"])


def fetch(db, project_id):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "Project not found")
    return project


def serialize(project):
    return {
        **{c.name: getattr(project, c.name) for c in project.__table__.columns},
        "content_hash": content_hash(project.files),
    }


@router.post("", status_code=201)
def create(body: ProjectCreate, db: Session = Depends(get_db)):
    p = Project(name=body.project_name, description=body.description, prompt=body.prompt, template=body.template)
    db.add(p)
    db.commit()
    return serialize(p)


@router.get("")
def listing(db: Session = Depends(get_db)):
    return [serialize(p) for p in db.scalars(select(Project).order_by(Project.id.desc()))]


@router.get("/{project_id}")
def detail(project_id: int, db: Session = Depends(get_db)):
    return serialize(fetch(db, project_id))


@router.post("/{project_id}/approve", dependencies=[Depends(operator_required)])
def approve(project_id: int, body: ApproveRequest, request: Request, db: Session = Depends(get_db)):
    p = fetch(db, project_id)
    if not p.files or body.content_hash != content_hash(p.files):
        raise HTTPException(409, "Content changed or no generated files; review again")
    from backend.services import generation_findings

    # The persisted findings of this exact hash (generation, fix or review); computed now if none exist.
    found = generation_findings.current(db, p, origin="approval")
    blocking = generation_findings.errors(found.result["findings"])
    if blocking:
        db.commit()  # keep the findings evidence even though approval is refused
        raise HTTPException(
            409,
            f"Content hash {body.content_hash} has unresolved error findings; static syntax, security, contract "
            "and wiring checks must pass before approval: "
            + "; ".join(f"[{item['stage']}] {item['file'] or ''}"
                        + (f" line {item['line']}" if item.get("line") else "") + f": {item['message'][:200]}"
                        for item in blocking[:5])
            + (f" (+{len(blocking) - 5} more)" if len(blocking) > 5 else ""),
        )
    from backend.services import approvals

    # The append-only record is what release decisions read; approved_hash stays for older readers.
    approval = approvals.record(db, subject_type=approvals.SOURCE, subject_id=p.id, content_hash=body.content_hash,
                                approver=request.state.actor, role=request.state.role, workspace_id=p.workspace_id,
                                reason="source reviewed: no error findings for this content hash "
                                       f"(findings record {found.id})")
    p.approved_hash = body.content_hash
    db.commit()
    return {"approved": True, "content_hash": p.approved_hash, "approval": approvals.view(approval)}


@router.patch("/{project_id}", dependencies=[Depends(admin)])
def edit(project_id: int, body: ProjectUpdate, db: Session = Depends(get_db)):
    project = fetch(db, project_id)
    if body.project_name is not None:
        if project.repository_url and body.project_name != project.name:
            raise HTTPException(409, "Published projects cannot be renamed; create a new draft instead")
        project.name = body.project_name
    if body.description is not None:
        project.description = body.description
    db.commit()
    return serialize(project)


@router.delete("/{project_id}", dependencies=[Depends(admin)], status_code=204)
def remove(project_id: int, db: Session = Depends(get_db)):
    project = fetch(db, project_id)
    # Preserve operational history while unlinking the deleted draft/source project.
    for model in [CodeReview, PipelineRun, Deployment, Diagnosis]:
        db.execute(update(model).where(model.project_id == project_id).values(project_id=None))
    from backend.models.tables import ArtifactCheck, ProjectGitHubBinding

    for model in [ArtifactCheck, ProjectGitHubBinding]:
        db.execute(delete(model).where(model.project_id == project_id))
    db.delete(project)
    db.commit()


NOT_PUBLISHED_CI = "not started · publish a GitHub pull request to run CI"
NOT_PUBLISHED_RELEASE = "not started · needs a merged pull request that passed CI"


@router.get("/{project_id}/journey")
def journey(project_id: int, db: Session = Depends(get_db)):
    from backend.core.security import content_hash
    from backend.services.kubernetes_service import KubernetesService, healthy
    from backend.models.tables import OperationReceipt, PipelineRun
    from sqlalchemy import select
    import re

    from backend.services import approvals

    project = fetch(db, project_id)
    approval = approvals.source_view(db, project)
    exact = approval is not None
    result = {
        "project_id": project_id,
        "name": project.name,
        "generation": "saved" if project.files else "not generated",
        "review": "approved exact source" if exact else "review required",
        "approval": approval,
        "pull_request": project.repository_url or None,
        # Say what unlocks each stage instead of an opaque "not linked".
        "ci": NOT_PUBLISHED_CI,
        "release": NOT_PUBLISHED_RELEASE,
        "monitoring": "no healthy preview or release yet",
        "errors": [],
    }
    from backend.core.config import settings

    cfg = settings()
    from backend.services.github_connections import project_repository, project_service

    repo = project_repository(db, project_id)
    result["source_hash"] = content_hash(project.files)
    result["links"] = {
        "CI workflow": f"https://github.com/{repo}/actions/workflows/ci.yml" if repo else None,
        "CD workflow": f"https://github.com/{repo}/actions/workflows/deploy.yml" if repo else None,
        "Kubernetes workload": f"/Kubernetes?project_id={project_id}",
        "Project monitoring": f"/Monitoring?project_id={project_id}",
        "Grafana dashboard": cfg.grafana_url
        + "?var-namespace="
        + cfg.kube_namespace
        + "&var-service=project-"
        + str(project_id)
        + "-preview",
        "Prometheus targets": "/Workspace_Operations?section=monitoring",
    }
    try:
        kube = KubernetesService()
        preview = kube.raw(f"project-{project_id}-preview")
        annotations = preview["metadata"].get("annotations", {})
        matches = annotations.get("nexora.ai/source-hash") == result["source_hash"]
        result["preview"] = {
            "deployment": preview["metadata"]["name"],
            "namespace": cfg.kube_namespace,
            "source_matches": matches,
            "status": "healthy" if healthy(preview) and matches else "not_verified",
            "images": [c["image"] for c in preview["spec"]["template"]["spec"]["containers"]],
        }
        if matches and healthy(preview):
            result["monitoring"] = "healthy Kubernetes preview of this exact source; CI release remains separate"
    except Exception:
        result["preview"] = None
    if not project.repository_url:
        result["next_action"] = (
            "Review and validate this source, then explicitly publish a GitHub pull request. Repository workflow links do not imply this draft has passed CI."
        )
        return result
    try:
        gh = project_service(db, project_id)
        prefix = f"https://github.com/{gh.repo}/pull/"
        number = project.repository_url.removeprefix(prefix)
        if not project.repository_url.startswith(prefix) or not re.fullmatch(r"\d+", number):
            raise ValueError("Project pull request does not match configured repository")
        pr = gh.request("GET", f"pulls/{number}")
        if not pr.get("merged"):
            sha = pr.get("head", {}).get("sha")
            result["commit_sha"] = sha
            records = gh.request("GET", "actions/runs", params={"head_sha": sha, "per_page": 20}).get(
                "workflow_runs", []
            )
            ci = next(
                (item for item in records if item.get("name") == "NEXORA CI" and item.get("head_sha") == sha), None
            )
            result["ci"] = (ci.get("conclusion") or ci["status"]) if ci else "awaiting PR CI"
            if ci:
                result["ci_url"] = ci["html_url"]
            result["release"] = "awaiting reviewed PR merge" if pr.get("state") == "open" else "PR closed without merge"
            result["next_action"] = "Inspect PR CI and approve merge before an immutable main release can be prepared."
            return result
        sha = pr["merge_commit_sha"]
        result["commit_sha"] = sha
        result["image"] = f"ghcr.io/{gh.repo.lower()}:{sha}"
        runs = gh.request(
            "GET",
            "actions/workflows/ci.yml/runs",
            params={"head_sha": sha, "branch": "main", "event": "push", "per_page": 10},
        )["workflow_runs"]
        matching = [run for run in runs if run["head_sha"] == sha]
        if matching:
            run = matching[0]
            result["ci"] = run.get("conclusion") or run["status"]
            result["ci_url"] = run["html_url"]
        else:
            result["ci"] = "awaiting main CI"
        cd_runs = gh.request("GET", "actions/workflows/deploy.yml/runs", params={"per_page": 20}).get(
            "workflow_runs", []
        )
        cd = next((item for item in cd_runs if item.get("head_sha") == sha), None)
        if cd:
            result["cd"] = cd.get("conclusion") or cd["status"]
            result["cd_url"] = cd["html_url"]
        attempts = list(
            db.scalars(
                select(PipelineRun)
                .where(PipelineRun.image_reference == result["image"], PipelineRun.github_run_id.like("delivery:%"))
                .order_by(PipelineRun.id.desc())
            )
        )
        if attempts:
            attempt = attempts[0]
            result["release"] = attempt.status
            receipt = db.get(OperationReceipt, attempt.github_run_id)
            if receipt:
                result["release_result"] = receipt.result
        elif result["ci"] == "success":
            result["release"] = "inspect prepared deliveries for this SHA"
        try:
            current = KubernetesService().raw("nexora-app")
            images = [
                container["image"]
                for container in current["spec"]["template"]["spec"]["containers"]
                if container["name"] == "app"
            ]
            from backend.models.tables import ApprovalRecord

            # Releases are pinned to the approved digest (repo@sha256:…), which is the same merged image.
            allowed = {result["image"]} | {
                approvals.pinned(result["image"], digest)
                for digest in db.scalars(select(ApprovalRecord.image_digest).where(
                    ApprovalRecord.source_revision == sha, ApprovalRecord.image_digest.is_not(None)))
            }
            result["monitoring"] = (
                "running exact merged image"
                if len(images) == 1 and images[0] in allowed and healthy(current)
                else "merged image is not currently healthy on the cluster"
            )
        except Exception:
            result["errors"].append("Cluster evidence unavailable")
    except Exception:
        result["errors"].append("GitHub lineage unavailable; verify workspace connection")
    return result
