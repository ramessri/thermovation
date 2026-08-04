import json
import re
import subprocess
import sys
from pathlib import Path

from app.config import OUTPUT_DIR, settings
from app.db import SessionLocal
from app.models import Job

STAGE_LINE = re.compile(r"^\[[^:\]]+:([a-zA-Z_]+)\]")
FAILED_LINE = re.compile(r"^\s*FAILED:\s*(.+)$")

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
RESULT_JSON_NAMES = {
    "report.json",
    "scale.json",
    "room_dims.json",
    "placement_3d.json",
}


def _work_dir_for(video_path: Path, job_output_dir: Path) -> Path:
    stem = video_path.stem.replace(" ", "_")
    return job_output_dir / stem


def _collect_result(work_dir: Path) -> dict:
    result: dict = {"work_dir": str(work_dir)}

    report_path = work_dir / "report.json"
    if report_path.exists():
        result["report"] = json.loads(report_path.read_text())

    images = sorted(
        str(p.relative_to(OUTPUT_DIR)).replace("\\", "/")
        for p in work_dir.rglob("*")
        if p.suffix.lower() in IMAGE_SUFFIXES
    )
    result["images"] = images

    json_files = sorted(
        str(p.relative_to(OUTPUT_DIR)).replace("\\", "/")
        for p in work_dir.rglob("*.json")
    )
    result["json_files"] = json_files

    return result


def run_job(job_id: str, video_path: Path) -> None:
    """Runs thermovation_ai/run.py for a single uploaded video and records the outcome.

    Invoked as a FastAPI BackgroundTask; opens its own DB session since the
    request-scoped session is gone by the time this executes.
    """
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        job.status = "running"
        job.stage = "frames"
        db.commit()

        job_output_dir = OUTPUT_DIR / job_id
        job_output_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            sys.executable,
            str(settings.thermovation_ai_dir / "run.py"),
            str(video_path),
            "--output", str(job_output_dir),
            "--calibrate",
            "--gpu",
            "--placement",
        ]

        proc = subprocess.Popen(
            cmd,
            cwd=settings.thermovation_ai_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        log_lines = []
        for line in proc.stdout:
            log_lines.append(line.rstrip("\n"))
            m = STAGE_LINE.match(line)
            if m:
                job.stage = m.group(1)
                db.commit()

        returncode = proc.wait()
        work_dir = _work_dir_for(video_path, job_output_dir)

        if returncode != 0:
            job.status = "failed"
            job.stage = "failed"
            job.error = "\n".join(log_lines[-50:]) or f"run.py exited with code {returncode}"
            db.commit()
            return

        result = _collect_result(work_dir)
        report = result.get("report")

        if report is None:
            # run.py can early-return (exit 0) without writing report.json when a
            # stage fails outright (e.g. no SfM reconstruction, no marker scale) —
            # that is a pipeline failure, not a success, even though the process exited cleanly.
            job.status = "failed"
            job.stage = "failed"
            failed_match = next(
                (m.group(1) for line in reversed(log_lines) if (m := FAILED_LINE.match(line))),
                None,
            )
            job.error = failed_match or "pipeline exited cleanly but produced no report.json"
        elif "error" in report:
            job.status = "failed"
            job.stage = "failed"
            job.error = report["error"]
        else:
            job.status = "done"
            job.stage = "completed"
        job.result_json = result
        db.commit()
    except Exception as exc:  # noqa: BLE001 - surface any unexpected failure on the job row
        job = db.get(Job, job_id)
        if job is not None:
            job.status = "failed"
            job.stage = "failed"
            job.error = str(exc)
            db.commit()
        raise
    finally:
        db.close()
