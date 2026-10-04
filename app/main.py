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
from app.paths import sample_frame_names, work_dir_for
from app.schemas import (FrameListResponse, JobCreateResponse, JobStatusResponse,
                         SelectFrameRequest)

PIPELINE_STAGES = ["stage_frames", "stage_calibrate", "stage_sfm", "stage_scale",
                    "stage_dims", "stage_depth_dims", "stage_placement", "finalize_job"]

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
MAX_PHOTO_BYTES = 50 * 1024**2  # 50 MiB — generous for a single phone photo
PHOTO_MAGIC_PREFIXES = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")  # JPEG, PNG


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
        input_type=job.input_type,
        video_filename=job.video_filename,
        created_at=job.created_at,
        updated_at=job.updated_at,
        result=job.result_json,
        error=job.error,
        selected_frame=job.selected_frame,
        quick_placement_status=job.quick_placement_status,
        quick_placement_result=job.quick_placement_json,
        quick_placement_error=job.quick_placement_error,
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


ALLOWED_PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png"}


@app.post("/jobs/photo", response_model=JobCreateResponse)
def create_photo_job(
    request: Request,
    file: UploadFile = File(...),
    depth_model: str = "depthpro",
    db: Session = Depends(get_db),
):
    """No SfM, no video pipeline — single_image_placement.py directly on the
    uploaded photo. Shares run_single_frame_placement with the frame-selection
    gallery (is_primary=True here since this IS the whole job)."""
    if depth_model not in ("metric_anything", "depthpro"):
        raise HTTPException(status_code=400, detail="depth_model must be metric_anything or depthpro")

    suffix = Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_PHOTO_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported file type '{suffix}', expected one of {sorted(ALLOWED_PHOTO_SUFFIXES)}",
        )

    content_length = request.headers.get("content-length")
    if content_length is not None and int(content_length) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=413, detail=f"file exceeds {MAX_PHOTO_BYTES} byte limit")

    header = file.file.read(8)
    file.file.seek(0)
    if not any(header.startswith(magic) for magic in PHOTO_MAGIC_PREFIXES):
        raise HTTPException(status_code=400, detail="file content doesn't look like a jpg/png")

    job = Job(video_filename=file.filename, input_type="photo", status="queued")
    db.add(job)
    db.commit()
    db.refresh(job)

    job_upload_dir = UPLOADS_DIR / job.id
    job_upload_dir.mkdir(parents=True, exist_ok=True)
    photo_path = job_upload_dir / Path(file.filename).name
    total = 0
    with photo_path.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_PHOTO_BYTES:
                out.close()
                photo_path.unlink(missing_ok=True)
                db.delete(job)
                db.commit()
                raise HTTPException(status_code=413, detail=f"file exceeds {MAX_PHOTO_BYTES} byte limit")
            out.write(chunk)

    celery_app.signature(
        "app.tasks.run_single_frame_placement",
        args=[job.id, str(photo_path)],
        kwargs={"depth_model": depth_model, "is_primary": True},
        immutable=True,
    ).apply_async(
        link_error=celery_app.signature(
            "app.tasks.mark_job_failed_from_error", args=[job.id], immutable=True
        )
    )

    return JobCreateResponse(job_id=job.id, status=job.status)


@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return _to_status_response(job)


@app.get("/jobs/{job_id}/frames", response_model=FrameListResponse)
def list_job_frames(job_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.input_type != "video":
        raise HTTPException(status_code=400, detail="frame gallery only applies to video jobs")

    frames_dir = work_dir_for(job_id, job.video_filename) / "frames"
    if not frames_dir.exists():
        return FrameListResponse(frames=[])
    names = sample_frame_names(frames_dir)
    rel_paths = [str((frames_dir / n).relative_to(OUTPUT_DIR)).replace("\\", "/") for n in names]
    return FrameListResponse(frames=rel_paths)


@app.post("/jobs/{job_id}/select-frame", response_model=JobStatusResponse)
def select_job_frame(job_id: str, body: SelectFrameRequest, db: Session = Depends(get_db)):
    """Dispatches run_single_frame_placement as an independent task — does NOT
    touch the main pipeline chain, which keeps running regardless of when (or
    whether) the user picks a frame."""
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.input_type != "video":
        raise HTTPException(status_code=400, detail="frame gallery only applies to video jobs")

    frame_name = Path(body.frame).name  # strip any path components — no traversal
    frames_dir = work_dir_for(job_id, job.video_filename) / "frames"
    frame_path = frames_dir / frame_name
    if not frame_path.is_file():
        raise HTTPException(status_code=404, detail="frame not found for this job")

    job.selected_frame = frame_name
    job.quick_placement_status = "pending"
    job.quick_placement_json = None
    job.quick_placement_error = None
    db.commit()
    db.refresh(job)

    celery_app.signature(
        "app.tasks.run_single_frame_placement",
        args=[job.id, str(frame_path)],
        kwargs={"depth_model": "depthpro", "is_primary": False},
        immutable=True,
    ).apply_async(
        link_error=celery_app.signature(
            "app.tasks.mark_quick_placement_failed_from_error", args=[job.id], immutable=True
        )
    )

    return _to_status_response(job)


app.mount("/files", StaticFiles(directory=str(OUTPUT_DIR)), name="files")

# Registered last: matches everything not already claimed by a route above
# (/jobs, /jobs/{id}, /files/...). html=True serves static/index.html at "/".
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
