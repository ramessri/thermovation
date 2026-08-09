import secrets
from pathlib import Path

from celery import chain
from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session
from fastapi import Depends
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.celery_app import celery_app
from app.config import OUTPUT_DIR, UPLOADS_DIR, settings
from app.db import Base, SessionLocal, engine
from app.models import Job
from app.schemas import JobCreateResponse, JobStatusResponse

PIPELINE_STAGES = ["stage_frames", "stage_calibrate", "stage_sfm", "stage_scale",
                    "stage_dims", "stage_placement", "finalize_job"]

SESSION_COOKIE = "session"
# Only these hold actual video/image data — the app shell (HTML/JS/CSS/manifest)
# and /login are left open so the page can load far enough to show a login form.
SESSION_PROTECTED_PREFIXES = ("/jobs", "/files")


class LoginRequest(BaseModel):
    username: str
    password: str


class SessionAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path.startswith(SESSION_PROTECTED_PREFIXES):
            if not secrets.compare_digest(
                request.cookies.get(SESSION_COOKIE, ""), settings.session_token
            ):
                return JSONResponse({"detail": "not logged in"}, status_code=401)
        return await call_next(request)


MAX_UPLOAD_BYTES = 2 * 1024**3  # 2 GiB — generous vs. the largest real video seen (214MB)
VIDEO_MAGIC = b"ftyp"  # ISO base media file box type, shared by both .mp4 and .mov


def _dispatch_pipeline(job_id: str) -> None:
    sig = chain(
        celery_app.signature(f"app.tasks.{name}", args=[job_id], immutable=True)
        for name in PIPELINE_STAGES
    )
    sig.apply_async(
        link_error=celery_app.signature(
            "app.tasks.mark_job_failed_from_error", args=[job_id], immutable=True
        )
    )


app = FastAPI(title="Thermovation Job API")
app.add_middleware(SessionAuthMiddleware)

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


@app.post("/login")
def login(body: LoginRequest, response: Response):
    if not (
        secrets.compare_digest(body.username, settings.login_user)
        and secrets.compare_digest(body.password, settings.login_password)
    ):
        raise HTTPException(status_code=401, detail="wrong username or password")
    response.set_cookie(
        SESSION_COOKIE,
        settings.session_token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,  # 30 days
    )
    return {"ok": True}


@app.post("/jobs", response_model=JobCreateResponse)
def create_job(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    suffix = Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported file type '{suffix}', expected one of {sorted(ALLOWED_SUFFIXES)}",
        )

    content_length = request.headers.get("content-length")
    if content_length is not None and int(content_length) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"file exceeds {MAX_UPLOAD_BYTES} byte limit")

    header = file.file.read(12)
    file.file.seek(0)
    if VIDEO_MAGIC not in header:
        raise HTTPException(status_code=400, detail="file content doesn't look like a video")

    job = Job(video_filename=file.filename, status="queued")
    db.add(job)
    db.commit()
    db.refresh(job)

    job_upload_dir = UPLOADS_DIR / job.id
    job_upload_dir.mkdir(parents=True, exist_ok=True)
    video_path = job_upload_dir / Path(file.filename).name
    total = 0
    with video_path.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                out.close()
                video_path.unlink(missing_ok=True)
                db.delete(job)
                db.commit()
                raise HTTPException(status_code=413, detail=f"file exceeds {MAX_UPLOAD_BYTES} byte limit")
            out.write(chunk)

    _dispatch_pipeline(job.id)

    return JobCreateResponse(job_id=job.id, status=job.status)


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return _to_status_response(job)


app.mount("/files", StaticFiles(directory=str(OUTPUT_DIR)), name="files")

# Registered last: matches everything not already claimed by a route above
# (/jobs, /jobs/{id}, /files/...). html=True serves static/index.html at "/".
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
