from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, UploadFile, File
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from fastapi import Depends

from app.config import OUTPUT_DIR, UPLOADS_DIR
from app.db import Base, SessionLocal, engine
from app.models import Job
from app.pipeline_runner import run_job
from app.schemas import JobCreateResponse, JobStatusResponse

app = FastAPI(title="Thermovation Job API")

ALLOWED_SUFFIXES = {".mov", ".mp4"}


@app.on_event("startup")
def on_startup() -> None:
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _to_status_response(job: Job) -> JobStatusResponse:
    return JobStatusResponse(
        job_id=job.id,
        status=job.status,
        stage=job.stage,
        video_filename=job.video_filename,
        created_at=job.created_at,
        updated_at=job.updated_at,
        result=job.result_json,
        error=job.error,
    )


@app.post("/jobs", response_model=JobCreateResponse)
def create_job(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    suffix = Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported file type '{suffix}', expected one of {sorted(ALLOWED_SUFFIXES)}",
        )

    job = Job(video_filename=file.filename, status="queued")
    db.add(job)
    db.commit()
    db.refresh(job)

    job_upload_dir = UPLOADS_DIR / job.id
    job_upload_dir.mkdir(parents=True, exist_ok=True)
    video_path = job_upload_dir / Path(file.filename).name
    with video_path.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            out.write(chunk)

    background_tasks.add_task(run_job, job.id, video_path)

    return JobCreateResponse(job_id=job.id, status=job.status)


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return _to_status_response(job)


app.mount("/files", StaticFiles(directory=str(OUTPUT_DIR)), name="files")
