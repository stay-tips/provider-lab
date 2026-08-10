from time import perf_counter
from typing import Any

from fastapi import Request

from provider_lab.models import TrafficEntry
from provider_lab.runtime import Runtime


class TrafficCapture:
    def __init__(self) -> None:
        self.started = perf_counter()

    async def record(
        self,
        runtime: Runtime,
        request: Request,
        *,
        provider: str,
        operation: str,
        response_status: int,
        response_body: Any,
        request_body: Any = None,
        response_headers: dict[str, str] | None = None,
        fault_rule_id: str | None = None,
        attempt_number: int = 1,
    ) -> None:
        safe_headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in {"host", "content-length"}
        }
        entry = TrafficEntry(
            timestamp=runtime.state.clock.now(),
            duration_ms=round((perf_counter() - self.started) * 1000, 3),
            provider=provider,
            operation=operation,
            method=request.method,
            url=str(request.url),
            query=dict(request.query_params),
            request_headers=safe_headers,
            request_body=request_body,
            response_status=response_status,
            response_headers=response_headers or {"content-type": "application/json"},
            response_body=response_body,
            matched_fault_rule=fault_rule_id,
            attempt_number=attempt_number,
        )
        async with runtime.state.lock:
            runtime.state.traffic.append(entry)
