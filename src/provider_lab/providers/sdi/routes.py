from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.models import CallbackRecord
from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/sdi", tags=["OpenAPI SDI"])

    async def execute(
        request: Request,
        operation: str,
        action: Callable[[], Awaitable[tuple[Any, int, Any]]],
        *,
        basic: bool = False,
    ) -> Response:
        capture = TrafficCapture()
        authorization = request.headers.get("authorization", "")
        expected = "Basic " if basic else "Bearer "
        if not authorization.startswith(expected):
            return await auth_error(
                runtime,
                request,
                capture,
                provider="openapi-sdi",
                operation=operation,
                body={"error": "unauthorized", "message": f"{expected.strip()} token required"},
            )
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="openapi-sdi",
            operation=operation,
        )
        if early is not None:
            return early
        body, status, request_body = await action()
        return await record_json(
            runtime,
            request,
            capture,
            provider="openapi-sdi",
            operation=operation,
            body=body,
            status=status,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/oauth/token")
    async def create_token(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            async with runtime.state.lock:
                token = runtime.state.next_id("sdi-token")
                runtime.state.resources["openapi-sdi"]["tokens"][token] = payload
            return {"token": token, "access_token": token, "token_type": "Bearer"}, 201, payload

        return await execute(request, "create_token", action, basic=True)

    @router.get("/oauth/credit")
    async def get_credit(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return {"data": {"credit": 1000.0, "currency": "EUR"}}, 200, None

        return await execute(request, "get_credit", action, basic=True)

    @router.get("/oauth/counters/month/{month}")
    async def get_monthly_counters(month: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                count = len(runtime.state.resources["openapi-sdi"]["invoices"])
            return {"data": {"month": month, "invoices": count}}, 200, None

        return await execute(request, "get_monthly_counters", action, basic=True)

    @router.post("/business_registry_configurations")
    async def activate_business(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            fiscal_id = payload.get("fiscal_id", "")
            async with runtime.state.lock:
                businesses = runtime.state.resources["openapi-sdi"][
                    "business_registry_configurations"
                ]
                if fiscal_id in businesses:
                    return (
                        {"error": "conflict", "message": "Fiscal ID already registered"},
                        409,
                        payload,
                    )
                resource_id = runtime.state.next_id("sdi-business")
                business = {"id": resource_id, **payload, "status": "active"}
                businesses[fiscal_id] = business
            return business, 201, payload

        return await execute(request, "activate_business", action)

    @router.get("/business_registry_configurations/{fiscal_id}")
    async def activation_status(fiscal_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                business = runtime.state.resources["openapi-sdi"][
                    "business_registry_configurations"
                ].get(fiscal_id)
            if business is None:
                return {"error": "not_found"}, 404, None
            return business, 200, None

        return await execute(request, "activation_status", action)

    @router.delete("/business_registry_configurations/{fiscal_id}")
    async def deactivate_business(fiscal_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                deleted = runtime.state.resources["openapi-sdi"][
                    "business_registry_configurations"
                ].pop(fiscal_id, None)
            if deleted is None:
                return {"error": "not_found"}, 404, None
            return {}, 204, None

        return await execute(request, "deactivate_business", action)

    @router.post("/api_configurations")
    async def configure_callbacks(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            async with runtime.state.lock:
                resource_id = runtime.state.next_id("sdi-api-config")
                configuration = {"id": resource_id, **payload}
                runtime.state.resources["openapi-sdi"]["api_configurations"][resource_id] = (
                    configuration
                )
            return configuration, 201, payload

        return await execute(request, "configure_callbacks", action)

    async def submit(request: Request, operation: str, product: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            xml = (await request.body()).decode("utf-8", errors="replace")
            async with runtime.state.lock:
                invoice_id = runtime.state.next_id("sdi-invoice")
                invoice = {
                    "uuid": invoice_id,
                    "id": invoice_id,
                    "product": product,
                    "marking": "delivered",
                    "created_at": runtime.state.clock.now().isoformat(),
                    "xml": xml,
                    "notifications": [],
                }
                runtime.state.resources["openapi-sdi"]["invoices"][invoice_id] = invoice
                notification = {
                    "type": "delivery-receipt",
                    "created_at": runtime.state.clock.advance(milliseconds=1).isoformat(),
                }
                runtime.state.resources["openapi-sdi"]["notifications"][invoice_id] = [notification]
                invoice["notifications"] = [notification]
                for configuration in runtime.state.resources["openapi-sdi"][
                    "api_configurations"
                ].values():
                    for callback in configuration.get("callbacks", []):
                        callback_id = runtime.state.next_id("callback")
                        runtime.state.callbacks[callback_id] = CallbackRecord(
                            id=callback_id,
                            provider="openapi-sdi",
                            target_url=callback.get("url", ""),
                            payload={"event": callback.get("event"), "uuid": invoice_id},
                        )
            return {"data": {"uuid": invoice_id, "id": invoice_id}}, 201, xml

        return await execute(request, operation, action)

    @router.post("/invoices")
    async def submit_invoice(request: Request) -> Response:
        return await submit(request, "submit_invoice", "standard")

    @router.post("/invoices_signature")
    async def submit_signed_invoice(request: Request) -> Response:
        return await submit(request, "submit_invoice", "signature")

    @router.post("/invoices_legal_storage")
    async def submit_stored_invoice(request: Request) -> Response:
        return await submit(request, "submit_invoice", "legal_storage")

    @router.post("/invoices_signature_legal_storage")
    async def submit_signed_stored_invoice(request: Request) -> Response:
        return await submit(request, "submit_invoice", "signature_legal_storage")

    @router.get("/invoices")
    async def invoice_status(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            invoice_id = request.query_params.get("uuid")
            async with runtime.state.lock:
                invoices = runtime.state.resources["openapi-sdi"]["invoices"]
                values = [invoices[invoice_id]] if invoice_id in invoices else []
            return {"data": values}, 200, None

        return await execute(request, "invoice_status", action)

    @router.get("/invoices_notifications/{invoice_id}")
    async def invoice_notifications(invoice_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                notifications = runtime.state.resources["openapi-sdi"]["notifications"].get(
                    invoice_id, []
                )
            return {"data": notifications}, 200, None

        return await execute(request, "invoice_notifications", action)

    return router
