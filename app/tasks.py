import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.celery_app import celery_app
from app.config import settings
from app.db import SessionLocal
from app.gpu_info import detect_gpu_info
from app.models import Job
from app.paths import collect_result, job_output_dir, video_path_for, work_dir_for

sys.path.insert(0, str(settings.thermovation_ai_dir))
from run import best_sparse_model  # noqa: E402  (thermovation_ai/run.py)

FPS = 2.0
MAX_DIM = 1440


class StageFailed(Exception):
    """Raised to abort the remaining chain links after a fatal stage failure."""


def _run(cmd: list, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True)


def _tail(proc) -> str:
    combined = (proc.stdout or "") + (proc.stderr or "")
    return combined.strip()[-2000:]


def _set_stage(db, job_id: str, stage: str) -> Job:
    job = db.get(Job, job_id)
    job.status = "running"
    job.stage = stage
    db.commit()
    return job


def _fail(db, job_id: str, error: str) -> None:
    job = db.get(Job, job_id)
    job.status = "failed"
    job.stage = "failed"
    job.error = error
    db.commit()


@celery_app.task(name="app.tasks.stage_frames")
def stage_frames(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "frames")
        video_path = video_path_for(job_id, job.video_filename)
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"

        proc = _run(
            [
                sys.executable, "01_frames/extract_frames.py", video_path,
                "--out", frames_dir, "--fps", FPS, "--max-dim", MAX_DIM,
            ],
            cwd=settings.thermovation_ai_dir,
        )
        if proc.returncode != 0:
            _fail(db, job_id, _tail(proc) or f"frame extraction failed (exit {proc.returncode})")
            raise StageFailed("frames")
    finally:
        db.close()


@celery_app.task(name="app.tasks.stage_calibrate")
def stage_calibrate(job_id: str) -> None:
    """Non-fatal: run.py continues (self-calibrating) if this errors."""
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "calibrate")
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"
        calib_path = work_dir / "calib.json"

        _run(
            [sys.executable, "02_calibration/calibrate_camera.py", frames_dir, "--output", calib_path],
            cwd=settings.thermovation_ai_dir,
        )
    finally:
        db.close()


@celery_app.task(name="app.tasks.stage_sfm")
def stage_sfm(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "sfm")
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"
        sfm_dir = work_dir / "sfm"
        calib_path = work_dir / "calib.json"

        cmd = [sys.executable, "03_reconstruction/run_sfm.py", frames_dir, "--output", sfm_dir]
        if calib_path.exists():
            cmd += ["--calib", calib_path]
        cmd += ["--gpu"]

        proc = _run(cmd, cwd=settings.thermovation_ai_dir)
        if proc.returncode != 0:
            _fail(db, job_id, _tail(proc) or f"SfM failed (exit {proc.returncode})")
            raise StageFailed("sfm")

        if best_sparse_model(sfm_dir) is None:
            _fail(db, job_id, "SfM produced no reconstruction")
            raise StageFailed("sfm")
    finally:
        db.close()


@celery_app.task(name="app.tasks.stage_scale")
def stage_scale(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "scale")
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"
        sfm_dir = work_dir / "sfm"

        model_dir = best_sparse_model(sfm_dir)
        if model_dir is None:
            _fail(db, job_id, "SfM produced no reconstruction")
            raise StageFailed("scale")

        proc = _run(
            [sys.executable, "04_scale/scale_sfm.py", model_dir, frames_dir],
            cwd=settings.thermovation_ai_dir,
        )
        if proc.returncode != 0:
            _fail(db, job_id, _tail(proc) or f"scale failed (exit {proc.returncode})")
            raise StageFailed("scale")

        if not (sfm_dir / "scale.json").exists():
            _fail(db, job_id, "no reliable marker scale")
            raise StageFailed("scale")
    finally:
        db.close()


@celery_app.task(name="app.tasks.stage_dims")
def stage_dims(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "dims")
        work_dir = work_dir_for(job_id, job.video_filename)
        sfm_dir = work_dir / "sfm"

        model_dir = best_sparse_model(sfm_dir)
        if model_dir is None:
            _fail(db, job_id, "SfM produced no reconstruction")
            raise StageFailed("dims")

        proc = _run(
            [sys.executable, "05_geometry/room_dims.py", sfm_dir, "--model", model_dir.name],
            cwd=settings.thermovation_ai_dir,
        )
        if proc.returncode != 0:
            _fail(db, job_id, _tail(proc) or f"room dimensions failed (exit {proc.returncode})")
            raise StageFailed("dims")
        # No further gate here — room_dims.py can exit 0 without writing room_dims.json
        # (e.g. insufficient point support); finalize_job just omits it from the report,
        # same as run.py's process_video() does.
    finally:
        db.close()


@celery_app.task(name="app.tasks.stage_depth_dims")
def stage_depth_dims(job_id: str) -> None:
    """Non-fatal/best-effort: an SfM-independent L/W/H estimate, run alongside
    (not instead of) room_dims.py's SfM-based numbers — length/width from the
    MetricAnything run, height from the DepthPro run. Two separate subprocess
    calls rather than one process loading both models, same reasoning as every
    stage here being its own subprocess: each model's VRAM is released before
    the next one loads (mind the 4GB-class GPU headroom — see OPERATIONS.md)."""
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "depth_dims")
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"
        depth_dir = work_dir / "depth_dims"

        for depth_model in ("metric_anything", "depthpro"):
            _run(
                [
                    sys.executable, "08_depth/metric_anything_room_dims.py",
                    "--frames-dir", frames_dir, "--out", depth_dir,
                    "--depth-model", depth_model,
                ],
                cwd=settings.thermovation_ai_dir,
            )
    finally:
        db.close()


@celery_app.task(name="app.tasks.stage_placement")
def stage_placement(job_id: str) -> None:
    """Non-fatal/best-effort: continues (placement_skipped) if this errors.
    Uses placement_depth.py (dense depth backprojection anchored to real SfM
    calibration), not placement_3d.py — placement_depth.py keeps its own
    frame auto-search; the frame-selection gallery does not feed this stage,
    see run_single_frame_placement for the picked-frame path instead."""
    db = SessionLocal()
    try:
        job = _set_stage(db, job_id, "placement")
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"
        sfm_dir = work_dir / "sfm"

        model_dir = best_sparse_model(sfm_dir)
        if model_dir is None:
            return

        _run(
            [sys.executable, "06_placement/placement_depth.py", sfm_dir, frames_dir, "--model", model_dir.name],
            cwd=settings.thermovation_ai_dir,
        )
    finally:
        db.close()


@celery_app.task(name="app.tasks.run_single_frame_placement")
def run_single_frame_placement(job_id: str, image_path: str, depth_model: str = "depthpro",
                               is_primary: bool = False) -> None:
    """Runs single_image_placement.py on ONE image — no SfM, no frame scanning.
    Two callers share this task:
      - the frame-selection gallery (is_primary=False): a side quest dispatched
        independently of the main pipeline chain the moment the user picks a
        frame, writes to the job's quick_placement_* fields, never touches
        job.status/stage.
      - a direct photo upload (is_primary=True): this IS the whole job, so it
        writes to the same status/stage/result_json/error fields finalize_job
        uses for the video pipeline.
    Both go through Celery's single-concurrency worker (--concurrency=1
    --pool=solo), so this never runs concurrently with a GPU-heavy chain stage
    even though it isn't part of the chain — load-bearing on a 4GB-class GPU.
    """
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        if is_primary:
            job.status = "running"
            job.stage = "quick_placement"
        else:
            job.quick_placement_status = "pending"
        db.commit()

        out_dir = job_output_dir(job_id) / "quick_placement"
        proc = _run(
            [
                sys.executable, "06_placement/single_image_placement.py", image_path,
                "--depth-model", depth_model, "--out", out_dir,
            ],
            cwd=settings.thermovation_ai_dir,
        )
        result_path = out_dir / "placement.json"

        job = db.get(Job, job_id)
        if proc.returncode != 0 or not result_path.exists():
            error = _tail(proc) or f"single-image placement failed (exit {proc.returncode})"
            if is_primary:
                job.status = "failed"
                job.stage = "failed"
                job.error = error
            else:
                job.quick_placement_status = "failed"
                job.quick_placement_error = error
            db.commit()
            return

        result = collect_result(out_dir)
        result["placement"] = json.loads(result_path.read_text())
        if is_primary:
            job.status = "done"
            job.stage = "completed"
            job.result_json = result
        else:
            job.quick_placement_status = "done"
            job.quick_placement_json = result
        db.commit()
    finally:
        db.close()


@celery_app.task(name="app.tasks.finalize_job")
def finalize_job(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        video_path = video_path_for(job_id, job.video_filename)
        work_dir = work_dir_for(job_id, job.video_filename)
        frames_dir = work_dir / "frames"
        sfm_dir = work_dir / "sfm"
        calib_path = work_dir / "calib.json"

        status: dict = {
            "video": video_path.name,
            "work_dir": str(work_dir),
            "frames": len(list(frames_dir.glob("*.jpg"))),
        }

        if calib_path.exists():
            status["calibration"] = json.loads(calib_path.read_text())
        else:
            status["calibration_skipped"] = True

        model_dir = best_sparse_model(sfm_dir)
        if model_dir is not None:
            status["sparse_model"] = model_dir.name

        scale_path = sfm_dir / "scale.json"
        if scale_path.exists():
            status["scale"] = json.loads(scale_path.read_text())

        dims_path = sfm_dir / "room_dims.json"
        if dims_path.exists():
            status["room_dims"] = json.loads(dims_path.read_text())

        depth_dir = work_dir / "depth_dims"
        ma_dims_path = depth_dir / "metric_anything_room_dims.json"
        dp_dims_path = depth_dir / "depthpro_room_dims.json"
        if ma_dims_path.exists() and dp_dims_path.exists():
            ma = json.loads(ma_dims_path.read_text())
            dp = json.loads(dp_dims_path.read_text())
            status["depth_room_dims"] = {
                "length_cm": ma.get("length_cm"),
                "width_cm": ma.get("width_cm"),
                "height_cm": dp.get("height_cm"),
                "length_width_source": "metric_anything",
                "height_source": "depthpro",
            }
        else:
            status["depth_room_dims_skipped"] = True

        placement_path = sfm_dir / "placement_depth.json"
        if placement_path.exists():
            status["placement"] = json.loads(placement_path.read_text())
        else:
            status["placement_skipped"] = True

        if job.created_at is not None:
            created = job.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            status["runtime_s"] = round((datetime.now(timezone.utc) - created).total_seconds(), 1)

        report_path = work_dir / "report.json"
        report_path.write_text(json.dumps(status, indent=2))

        job.result_json = collect_result(work_dir)
        job.status = "done"
        job.stage = "completed"
        db.commit()
    finally:
        db.close()


@celery_app.task(name="app.tasks.mark_job_failed_from_error")
def mark_job_failed_from_error(job_id: str) -> None:
    """Safety-net errback: catches unexpected task crashes a stage's own except
    block didn't anticipate (DB errors, bugs), so a job can't get stuck in
    "running" forever with no error recorded."""
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        if job is not None and job.status != "failed":
            job.status = "failed"
            job.stage = "failed"
            job.error = job.error or "pipeline task raised an unexpected error"
            db.commit()
    finally:
        db.close()


@celery_app.task(name="app.tasks.mark_quick_placement_failed_from_error")
def mark_quick_placement_failed_from_error(job_id: str) -> None:
    """Safety-net errback for run_single_frame_placement's is_primary=False path
    (the frame-gallery side quest) — mirrors mark_job_failed_from_error, but must
    NOT touch job.status/stage, since a quick-preview crash isn't a main-chain
    failure. Without this, an exception the task's own try/except didn't
    anticipate leaves quick_placement_status stuck on "pending" forever."""
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        if job is not None and job.quick_placement_status != "failed":
            job.quick_placement_status = "failed"
            job.quick_placement_error = job.quick_placement_error or "quick placement task raised an unexpected error"
            db.commit()
    finally:
        db.close()


@celery_app.task(name="app.tasks.gpu_probe")
def gpu_probe() -> dict:
    return detect_gpu_info()
