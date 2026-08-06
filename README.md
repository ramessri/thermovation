# thermovation

FastAPI service that runs the [thermovation_ai](https://github.com/ramessri/thermovation_ai)
pipeline as a job: upload a video, poll a job id, get back the result JSON and images.

## Setup

`thermovation_ai/` is gitignored — clone it once:

```
git clone https://github.com/ramessri/thermovation_ai.git thermovation_ai
```

Then:

```
copy .env.example .env
docker compose up -d
```

That's it — `web` (FastAPI + frontend), `postgres`, and `worker` (GPU pipeline) all run as
Docker containers. Only Docker itself needs to be installed on the host; Open `http://localhost:8000`.

(`copy` is Windows; use `cp` elsewhere. `.env` defaults assume `thermovation_ai/` sits next to
`app/`, and must also point `CELERY_BROKER_URL`/`CELERY_RESULT_BACKEND` at the Redis broker
on the Oracle VM — see `deploy/oracle-vm/README.md` to stand that up first.)

The `worker` service in `docker-compose.yml` builds `Dockerfile.worker` (CUDA-enabled
`pycolmap`, GPU passed through via Compose's `deploy.resources.reservations.devices`) and
is the only thing that actually runs the pipeline stages — `app/tasks.py` dispatches to it
over Celery, `app/main.py` never imports the pipeline's heavy dependencies directly. The
`web` service (`Dockerfile.web`) is a separate, much lighter image with no GPU/pycolmap
dependencies — it's fine to run `web` on a machine without a GPU as long as `worker` runs
somewhere that has one and can reach the same Postgres/Redis.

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

- Each pipeline stage (`frames`, `calibrate`, `sfm`, `scale`, `dims`, `placement`, plus a
  `finalize_job` report step) is its own Celery task in `app/tasks.py`, chained via
  `celery.chain(...)` from `app/main.py`. Each task shells out to the matching script under
  `thermovation_ai/` (`01_frames/extract_frames.py` … `06_placement/placement_3d.py`) exactly
  like `run.py`'s own orchestrator does, and reads/writes the same fixed on-disk paths — so a
  task's *internal* implementation can change later without touching the chain.
- Fatal stages (`frames`, `sfm`, `scale`, `dims`) abort the rest of the chain and mark the job
  `failed` on any subprocess error; `calibrate` and `placement` are non-fatal/best-effort and
  let the chain continue, matching `run.py`'s own behavior.
- Job progress (`GET /jobs/{id}`'s `stage` field) is now set directly by whichever task is
  running, not scraped from subprocess stdout.
- Flower (on the Oracle VM, see `deploy/oracle-vm/`) gives at-a-glance worker/task status
  instead of only polling `GET /jobs/{id}`.
- The worker knows its own GPU: `app/gpu_info.py` (via `nvidia-smi`) logs a GPU banner on
  worker startup and backs the `app.tasks.gpu_probe` task, inspectable from Flower.

## Layout

- `app/` — FastAPI app, `jobs` table (Postgres), Celery app + tasks
- `thermovation_ai/` — pipeline, fetched separately (gitignored)
- `storage/uploads/<job_id>/`, `storage/output/<job_id>/` — per-job files (gitignored)
- `docker-compose.yml` — Postgres + dockerized GPU worker (dev PC)
- `deploy/oracle-vm/` — Redis (broker) + Flower, applied on the Oracle VM over SSH
- `requirements-worker.txt`, `Dockerfile.worker` — the worker's own, lighter dependency set
