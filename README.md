# thermovation

FastAPI service that runs the [thermovation_ai](https://github.com/ramessri/thermovation_ai)
pipeline as a job: upload a video, poll a job id, get back the result JSON and images.

## Setup

`thermovation_ai/` is gitignored — clone it yourself once:

```
git clone https://github.com/ramessri/thermovation_ai.git thermovation_ai
```

Then:

```
pip install -r requirements.txt
pip install -r thermovation_ai/requirements.txt
docker compose up -d
copy .env.example .env
uvicorn app.main:app --reload
```

(`copy` is Windows; use `cp` elsewhere. `.env` defaults assume `thermovation_ai/` sits next to
`app/`.)

`--gpu` in `app/pipeline_runner.py` requires CUDA-enabled `torch`/`pycolmap`; remove it to run
on CPU.

## API

- `POST /jobs` — multipart upload, field `file` (`.mov`/`.mp4`). Returns `{job_id, status}`.
- `GET /jobs/{id}` — `{status, stage, result, error}`. `status`: `queued` → `running` →
  `done`/`failed`. `stage`: current pipeline step (`frames`, `sfm`, `scale`, `dims`,
  `placement`).
- Files in `result.images` / `result.json_files` are served at `/files/<path>`.

```
curl -X POST http://localhost:8000/jobs -F "file=@thermovation_ai/dataset/IMG_3126.mov"
curl http://localhost:8000/jobs/<job_id>
```

A 4K video takes several minutes end to end.

## Notes

- `app/pipeline_runner.py` runs `thermovation_ai/run.py <video> --calibrate --gpu --placement`
  per job and reads `report.json` from its work dir when done.
- `run.py` can exit 0 without writing `report.json` if a stage fails (no SfM reconstruction, no
  marker scale). The runner treats a missing `report.json` as a failure and takes the reason
  from `run.py`'s `FAILED: ...` line.
- Jobs run via FastAPI `BackgroundTasks`, synchronously, no queue.

## Layout

- `app/` — FastAPI app, `jobs` table (Postgres), pipeline runner
- `thermovation_ai/` — pipeline, fetched separately (gitignored)
- `storage/uploads/<job_id>/`, `storage/output/<job_id>/` — per-job files (gitignored)
- `docker-compose.yml` — Postgres
