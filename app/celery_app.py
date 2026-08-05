import logging

from celery import Celery
from celery.signals import worker_ready

from app.config import settings
from app.gpu_info import gpu_banner

logger = logging.getLogger(__name__)

celery_app = Celery(
    "thermovation",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks"],
)

celery_app.conf.update(
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_send_task_events=True,  # Flower needs these to show live worker/task state
    task_send_sent_event=True,
    # No dedicated queues yet — add entries here when a second, bigger-GPU worker
    # joins and heavier stages (e.g. a future segmentation task) should route to it.
    task_routes={},
)


@worker_ready.connect
def _log_gpu_on_startup(**kwargs) -> None:
    logger.info(gpu_banner())
