from provider_lab.config import Settings
from provider_lab.core.state import InMemoryStateStore
from provider_lab.providers.stripe.webhooks import StripeWebhookDispatcher


class Runtime:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.state = InMemoryStateStore(
            seed=self.settings.seed,
            initial_time=self.settings.initial_time,
        )
        self.stripe_webhooks = StripeWebhookDispatcher(
            url=self.settings.stripe_webhook_url,
            secret=self.settings.stripe_webhook_secret,
            retry_schedule=self.settings.stripe_webhook_retry_schedule,
            timeout=self.settings.stripe_webhook_timeout,
        )
        self.state.reset_listeners.append(self._on_reset)

    def _on_reset(self, provider: str | None) -> None:
        if provider in (None, "stripe"):
            self.stripe_webhooks.reset()
