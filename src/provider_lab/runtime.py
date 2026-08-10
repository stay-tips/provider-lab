from provider_lab.config import Settings
from provider_lab.core.state import InMemoryStateStore


class Runtime:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.state = InMemoryStateStore(
            seed=self.settings.seed,
            initial_time=self.settings.initial_time,
        )
