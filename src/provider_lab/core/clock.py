from datetime import UTC, datetime, timedelta


class DeterministicClock:
    def __init__(self, initial_time: str) -> None:
        self._initial = self._parse(initial_time)
        self._now = self._initial

    @staticmethod
    def _parse(value: str) -> datetime:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def set(self, value: datetime) -> None:
        self._now = value.astimezone(UTC)

    def advance(self, *, milliseconds: int = 1) -> datetime:
        self._now += timedelta(milliseconds=milliseconds)
        return self._now

    def reset(self) -> None:
        self._now = self._initial
