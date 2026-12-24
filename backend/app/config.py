from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "HoopPrint API"
    environment: str = "development"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_jwt_secret: str = ""
    supabase_service_role_key: str = ""

    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # Run the clip queue worker inside the API process. Off for CLI scripts / tests.
    clip_worker_enabled: bool = True

    # Downloaded clips are kept on local disk briefly so frame scrubbing and
    # processing don't re-download them. Empty dir means the system temp dir.
    clip_cache_dir: str = ""
    clip_cache_ttl_s: float = 600
    clip_cache_max_mb: int = 2048

    # Pose extraction (see app/services/pose_extraction.py and
    # `python -m app.scripts.eval_pipeline` to compare settings). Defaults picked
    # 2026-12-22 on 24 clips: steadiest wrists and fewest false passes, ~30s worst case.
    pose_model: str = "full"  # lite | full | heavy
    pose_frame_step: int = 2  # run pose on every Nth frame
    pose_source_max_side: int = 1280  # downscale sources above this before pose
    pose_full_frame_side: int = 1280  # image size MediaPipe sees in individual mode
    pose_smoothing: bool = True  # One Euro filter on landmarks after extraction

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


def get_settings() -> Settings:
    return Settings()
