from pathlib import Path

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg2://thermovation:thermovation@localhost:5432/thermovation"
    storage_dir: Path = Path("./storage")
    thermovation_ai_dir: Path = Path("./thermovation_ai")
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    login_user: str = "thermovation"
    login_password: str = "changeme"
    session_token: str = "changeme"

    class Config:
        env_file = ".env"


settings = Settings()
settings.storage_dir = settings.storage_dir.resolve()
settings.thermovation_ai_dir = settings.thermovation_ai_dir.resolve()

UPLOADS_DIR = settings.storage_dir / "uploads"
OUTPUT_DIR = settings.storage_dir / "output"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
