from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROVIDER_LAB_", env_file=".env")

    host: str = "0.0.0.0"
    provider_port: int = 9090
    management_port: int = 9091
    seed: int = 42
    initial_time: str = "2026-01-01T00:00:00Z"
    frontend_dist: Path = Path("frontend/dist")
