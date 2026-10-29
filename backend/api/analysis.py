from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from backend.core.database import get_db
from backend.api.projects import fetch
from backend.models.tables import CodeReview
from backend.schemas.requests import AnalyzeRequest
from backend.services.ast_service import analyze

router = APIRouter(tags=["Analysis"])


@router.post("/api/analyze")
def analysis(body: AnalyzeRequest, db: Session = Depends(get_db)):
    if body.project_id is not None:
        fetch(db, body.project_id)
    result = analyze(body.source, body.file_path, body.tools)
    db.add(CodeReview(project_id=body.project_id, file_path=body.file_path, findings_json=result))
    db.commit()
    return result
