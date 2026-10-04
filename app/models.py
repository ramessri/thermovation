import uuid

from sqlalchemy import Column, DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from app.db import Base


class Job(Base):
    __tablename__ = "jobs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    status = Column(String, nullable=False, default="queued")  # queued|running|done|failed
    stage = Column(String, nullable=True)
    input_type = Column(String, nullable=False, default="video")  # video|photo
    video_filename = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    result_json = Column(JSONB, nullable=True)
    error = Column(Text, nullable=True)

    # Quick single-frame placement (video jobs only) — a side quest dispatched
    # independently of the main chain when the user picks a frame from the
    # gallery. Not used for photo jobs: those track their one-shot result
    # through the fields above instead (status/stage/result_json/error).
    selected_frame = Column(String, nullable=True)
    quick_placement_status = Column(String, nullable=True)  # null|pending|done|failed
    quick_placement_json = Column(JSONB, nullable=True)
    quick_placement_error = Column(Text, nullable=True)
