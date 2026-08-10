import asyncio
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from provider_lab.core.faults import consume_fault
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime


async def apply_fault(
    runtime: Runtime,
    request: Request,
    capture: TrafficCapture,
    *,
    provider: str,
    operation: str,
) -> tuple[Response | None, str | None, int]:
    effect, rule_id, attempt = await consume_fault(runtime, provider, operation)
    if effect is None or effect.type == "normal":
        return None, rule_id, attempt
    if effect.type == "latency":
        await asyncio.sleep((effect.delay_ms or 0) / 1000)
        return None, rule_id, attempt
    if effect.type == "malformed_body":
        await capture.record(
            runtime,
            request,
            provider=provider,
            operation=operation,
            response_status=200,
            response_body="{malformed",
            response_headers={"content-type": "application/json"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response("{malformed", media_type="application/json"), rule_id, attempt
    status = effect.status or 500
    body = {"error": {"type": "provider-lab-fault", "message": f"Injected HTTP {status}"}}
    await capture.record(
        runtime,
        request,
        provider=provider,
        operation=operation,
        response_status=status,
        response_body=body,
        fault_rule_id=rule_id,
        attempt_number=attempt,
    )
    return JSONResponse(body, status_code=status), rule_id, attempt


async def auth_error(
    runtime: Runtime,
    request: Request,
    capture: TrafficCapture,
    *,
    provider: str,
    operation: str,
    body: Any | None = None,
) -> JSONResponse:
    response_body = body or {"error": {"type": "authentication-error", "message": "Unauthorized"}}
    await capture.record(
        runtime,
        request,
        provider=provider,
        operation=operation,
        response_status=401,
        response_body=response_body,
    )
    return JSONResponse(response_body, status_code=401)


async def record_json(
    runtime: Runtime,
    request: Request,
    capture: TrafficCapture,
    *,
    provider: str,
    operation: str,
    body: Any,
    status: int = 200,
    request_body: Any = None,
    fault_rule_id: str | None = None,
    attempt_number: int = 1,
) -> JSONResponse:
    await capture.record(
        runtime,
        request,
        provider=provider,
        operation=operation,
        response_status=status,
        response_body=body,
        request_body=request_body,
        fault_rule_id=fault_rule_id,
        attempt_number=attempt_number,
    )
    return JSONResponse(body, status_code=status)
