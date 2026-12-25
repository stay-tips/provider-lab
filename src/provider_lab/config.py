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
    #: Stripe webhook endpoint (STA-70): where the Lab posts its events, e.g. the API's
    #: ``http://127.0.0.1:8080/webhooks/stripe``. Unset: events are only recorded.
    stripe_webhook_url: str | None = None
    #: Signing secret shared with the API (its ``STRIPE_WEBHOOK_SECRET``). Locally a synthetic
    #: value such as ``whsec_provider_lab_local``: never the secret of a real Stripe endpoint.
    stripe_webhook_secret: str | None = None
    #: Seconds to wait before each retry of an event the endpoint did not accept with a 2xx.
    stripe_webhook_retry_schedule: str = "10,60,300"
    stripe_webhook_timeout: float = 10.0
