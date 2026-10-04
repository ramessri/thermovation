import json
from pathlib import Path

from app.config import OUTPUT_DIR, UPLOADS_DIR

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
FRAME_GALLERY_TARGET = 24


def sample_frame_names(frames_dir: Path, target: int = FRAME_GALLERY_TARGET) -> list[str]:
    """Evenly-spaced frame filenames for the pick-a-frame gallery, not a literal
    every-Nth stride — guarantees the first and last frame are included and the
    picks spread across the whole video regardless of how many frames were
    extracted. Returns every frame if there are already <= target."""
    frames = sorted(p.name for p in frames_dir.glob("*.jpg"))
    if len(frames) <= target:
        return frames
    step = (len(frames) - 1) / (target - 1)
    idx = sorted({round(i * step) for i in range(target)})
    return [frames[i] for i in idx]


def video_path_for(job_id: str, video_filename: str) -> Path:
    return UPLOADS_DIR / job_id / Path(video_filename).name


def work_dir_for(job_id: str, video_filename: str) -> Path:
    stem = Path(video_filename).stem.replace(" ", "_")
    return OUTPUT_DIR / job_id / stem


def job_output_dir(job_id: str) -> Path:
    return OUTPUT_DIR / job_id


def collect_result(work_dir: Path) -> dict:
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
