from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.models.tables import Project, CodeReview
from backend.schemas.requests import GenerateRequest
from backend.services.generator_service import generate
from backend.core.security import content_hash

router = APIRouter(tags=["Generation"])


@router.get("/api/models")
def models():
    from backend.services.model_service import installed_models

    return installed_models()


@router.post("/api/generate", status_code=201)
def generation(body: GenerateRequest, db: Session = Depends(get_db)):
    try:
        if body.model is not None:
            from backend.services.model_service import validate_model

            validate_model(body.model)
        result = generate(body.prompt, body.template, model_name=body.model)
    except HTTPException:
        raise
    except ValueError:
        raise
    except Exception as exc:
        raise HTTPException(
            503, f"LLM generation unavailable ({type(exc).__name__}); check Ollama/model configuration"
        ) from exc
    p = Project(name=body.project_name, prompt=body.prompt, template=body.template, files=result["files"])
    db.add(p)
    db.flush()
    for path, report in result["validation"].items():
        db.add(CodeReview(project_id=p.id, file_path=path, findings_json=report))
    db.commit()
    return {"project_id": p.id, **result, "file_list": list(p.files), "content_hash": content_hash(p.files)}
