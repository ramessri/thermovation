from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel


class JobCreateResponse(BaseModel):
    job_id: str
    status: str


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    stage: Optional[str]
    input_type: str
    video_filename: str
    created_at: datetime
    updated_at: datetime
    result: Optional[dict[str, Any]]
    error: Optional[str]
    selected_frame: Optional[str]
    quick_placement_status: Optional[str]
    quick_placement_result: Optional[dict[str, Any]]
    quick_placement_error: Optional[str]

    class Config:
        from_attributes = True


class FrameListResponse(BaseModel):
    frames: list[str]


class SelectFrameRequest(BaseModel):
    frame: str
