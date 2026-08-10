from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/stripe/v1", tags=["Stripe"])

    async def form(request: Request) -> dict[str, Any]:
        parsed = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        return {key: values[-1] if len(values) == 1 else values for key, values in parsed.items()}

    async def execute(
        request: Request,
        operation: str,
        action: Callable[[], Awaitable[tuple[Any, int, Any]]],
    ) -> Response:
        capture = TrafficCapture()
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return await auth_error(
                runtime,
                request,
                capture,
                provider="stripe",
                operation=operation,
                body={
                    "error": {
                        "type": "invalid_request_error",
                        "message": "Invalid API Key provided",
                    }
                },
            )
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="stripe",
            operation=operation,
        )
        if early is not None:
            return early
        body, status, request_body = await action()
        return await record_json(
            runtime,
            request,
            capture,
            provider="stripe",
            operation=operation,
            body=body,
            status=status,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    def stripe_id(prefix: str) -> str:
        return runtime.state.next_id(prefix).replace("-", "_", 1)

    async def create_idempotent(
        request: Request,
        *,
        operation: str,
        resource: str,
        prefix: str,
        build: Callable[[str, dict[str, Any]], dict[str, Any]],
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await form(request)
            idempotency_key = request.headers.get("idempotency-key")
            async with runtime.state.lock:
                resources = runtime.state.resources["stripe"]
                cache_key = f"{operation}:{idempotency_key}" if idempotency_key else None
                if cache_key and cache_key in resources["idempotency"]:
                    existing_id = resources["idempotency"][cache_key]
                    return resources[resource][existing_id], 200, payload
                resource_id = stripe_id(prefix)
                created = build(resource_id, payload)
                resources[resource][resource_id] = created
                if cache_key:
                    resources["idempotency"][cache_key] = resource_id
            return created, 200, payload

        return await execute(request, operation, action)

    @router.post("/customers")
    async def create_customer(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": resource_id,
                "object": "customer",
                "email": payload.get("email"),
                "name": payload.get("name"),
                "metadata": {
                    key.removeprefix("metadata[").removesuffix("]"): value
                    for key, value in payload.items()
                    if key.startswith("metadata[")
                },
            }

        return await create_idempotent(
            request,
            operation="create_customer",
            resource="customers",
            prefix="cus",
            build=build,
        )

    @router.post("/setup_intents")
    async def create_setup_intent(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": resource_id,
                "object": "setup_intent",
                "client_secret": f"{resource_id}_secret_synthetic",
                "customer": payload.get("customer"),
                "status": "requires_payment_method",
                "usage": payload.get("usage", "off_session"),
            }

        return await create_idempotent(
            request,
            operation="create_setup_intent",
            resource="setup_intents",
            prefix="seti",
            build=build,
        )

    @router.post("/payment_intents")
    async def create_payment_intent(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            amount = int(payload.get("amount", 0))
            return {
                "id": resource_id,
                "object": "payment_intent",
                "amount": amount,
                "amount_capturable": amount if payload.get("capture_method") == "manual" else 0,
                "amount_received": 0,
                "capture_method": payload.get("capture_method", "automatic"),
                "client_secret": f"{resource_id}_secret_synthetic",
                "currency": payload.get("currency", "eur"),
                "customer": payload.get("customer"),
                "status": "requires_confirmation",
            }

        return await create_idempotent(
            request,
            operation="create_payment_intent",
            resource="payment_intents",
            prefix="pi",
            build=build,
        )

    async def payment_intent_action(
        request: Request,
        intent_id: str,
        operation: str,
        mutate: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await form(request) if request.method == "POST" else {}
            async with runtime.state.lock:
                intent = runtime.state.resources["stripe"]["payment_intents"].get(intent_id)
                if intent is None:
                    return (
                        {
                            "error": {
                                "type": "invalid_request_error",
                                "code": "resource_missing",
                                "message": f"No such payment_intent: '{intent_id}'",
                            }
                        },
                        404,
                        payload,
                    )
                if mutate:
                    mutate(intent, payload)
                result = dict(intent)
            return result, 200, payload

        return await execute(request, operation, action)

    @router.get("/payment_intents/{intent_id}")
    async def retrieve_payment_intent(intent_id: str, request: Request) -> Response:
        return await payment_intent_action(request, intent_id, "retrieve_payment_intent")

    @router.post("/payment_intents/{intent_id}/capture")
    async def capture_payment_intent(intent_id: str, request: Request) -> Response:
        def capture(intent: dict[str, Any], payload: dict[str, Any]) -> None:
            amount = int(payload.get("amount_to_capture", intent["amount"]))
            intent["amount_received"] = amount
            intent["amount_capturable"] = 0
            intent["status"] = "succeeded"

        return await payment_intent_action(request, intent_id, "capture_payment_intent", capture)

    @router.post("/payment_intents/{intent_id}/cancel")
    async def cancel_payment_intent(intent_id: str, request: Request) -> Response:
        def cancel(intent: dict[str, Any], payload: dict[str, Any]) -> None:
            intent["status"] = "canceled"
            intent["cancellation_reason"] = payload.get("cancellation_reason")
            intent["amount_capturable"] = 0

        return await payment_intent_action(request, intent_id, "cancel_payment_intent", cancel)

    @router.post("/transfers")
    async def create_transfer(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": resource_id,
                "object": "transfer",
                "amount": int(payload.get("amount", 0)),
                "currency": payload.get("currency", "eur"),
                "destination": payload.get("destination"),
                "description": payload.get("description"),
                "reversed": False,
            }

        return await create_idempotent(
            request,
            operation="create_transfer",
            resource="transfers",
            prefix="tr",
            build=build,
        )

    return router
