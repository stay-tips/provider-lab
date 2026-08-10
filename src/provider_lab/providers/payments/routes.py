from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

Action = Callable[[], Awaitable[tuple[Any, int, Any]]]


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(tags=["Payment providers"])

    async def execute(
        request: Request,
        provider: str,
        operation: str,
        action: Action,
        *,
        auth: str | None = "bearer",
    ) -> Response:
        capture = TrafficCapture()
        authorization = request.headers.get("authorization", "")
        expected = {"bearer": "Bearer ", "basic": "Basic "}.get(auth)
        if expected and not authorization.startswith(expected):
            return await auth_error(
                runtime,
                request,
                capture,
                provider=provider,
                operation=operation,
                body={"error": "unauthorized", "message": f"{expected.strip()} auth required"},
            )
        early, rule_id, attempt = await apply_fault(
            runtime, request, capture, provider=provider, operation=operation
        )
        if early is not None:
            return early
        body, status, request_body = await action()
        return await record_json(
            runtime,
            request,
            capture,
            provider=provider,
            operation=operation,
            body=body,
            status=status,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    async def payload(request: Request) -> dict[str, Any]:
        try:
            value = await request.json()
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    @router.post("/paypal/v1/oauth2/token")
    async def paypal_token(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            form = dict(parse_qsl((await request.body()).decode("utf-8")))
            async with runtime.state.lock:
                token_id = runtime.state.next_id("paypal-token")
                runtime.state.resources["paypal"]["tokens"][token_id] = {
                    "id": token_id,
                    "grant_type": form.get("grant_type", "client_credentials"),
                }
            return (
                {
                    "scope": "openid https://uri.paypal.com/services/payments/payment",
                    "access_token": token_id,
                    "token_type": "Bearer",
                    "app_id": "APP-PROVIDER-LAB",
                    "expires_in": 32400,
                },
                200,
                form,
            )

        return await execute(request, "paypal", "create_access_token", action, auth="basic")

    @router.post("/paypal/v2/checkout/orders")
    async def paypal_create_order(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                order_id = runtime.state.next_id("paypal-order")
                order = {
                    "id": order_id,
                    "intent": data.get("intent", "CAPTURE"),
                    "status": "CREATED",
                    "purchase_units": data.get("purchase_units", []),
                    "links": [
                        {
                            "href": f"https://example.invalid/paypal/approve/{order_id}",
                            "rel": "approve",
                            "method": "GET",
                        },
                        {
                            "href": (
                                f"{str(request.base_url).rstrip('/')}/paypal/v2/checkout/"
                                f"orders/{order_id}"
                            ),
                            "rel": "self",
                            "method": "GET",
                        },
                    ],
                }
                runtime.state.resources["paypal"]["orders"][order_id] = order
            return order, 201, data

        return await execute(request, "paypal", "create_order", action)

    @router.get("/paypal/v2/checkout/orders/{order_id}")
    async def paypal_get_order(order_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                order = runtime.state.resources["paypal"]["orders"].get(order_id)
            return (order, 200, None) if order else ({"name": "RESOURCE_NOT_FOUND"}, 404, None)

        return await execute(request, "paypal", "get_order", action)

    @router.post("/paypal/v2/checkout/orders/{order_id}/capture")
    async def paypal_capture_order(order_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                order = runtime.state.resources["paypal"]["orders"].get(order_id)
                if order:
                    order["status"] = "COMPLETED"
                    order["purchase_units"] = [
                        {
                            **unit,
                            "payments": {
                                "captures": [
                                    {
                                        "id": runtime.state.next_id("paypal-capture"),
                                        "status": "COMPLETED",
                                        "amount": unit.get("amount", {}),
                                    }
                                ]
                            },
                        }
                        for unit in order["purchase_units"]
                    ]
            return (order, 201, None) if order else ({"name": "RESOURCE_NOT_FOUND"}, 404, None)

        return await execute(request, "paypal", "capture_order", action)

    @router.post("/paypal/v1/notifications/verify-webhook-signature")
    async def paypal_verify_webhook(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            required = {
                "auth_algo",
                "cert_url",
                "transmission_id",
                "transmission_sig",
                "transmission_time",
                "webhook_id",
                "webhook_event",
            }
            status = "SUCCESS" if required.issubset(data) else "FAILURE"
            return {"verification_status": status}, 200, data

        return await execute(request, "paypal", "verify_webhook_signature", action)

    @router.post("/klarna/payments/v1/sessions")
    async def klarna_create_session(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                session_id = runtime.state.next_id("klarna-session")
                session = {
                    "session_id": session_id,
                    "client_token": f"{session_id}-client-token",
                    "status": "pending",
                    "payment_method_categories": [
                        {"identifier": "pay_later", "name": "Pay later"},
                        {"identifier": "pay_over_time", "name": "Pay in instalments"},
                    ],
                    **data,
                }
                runtime.state.resources["klarna"]["sessions"][session_id] = session
            return session, 200, data

        return await execute(request, "klarna", "create_session", action, auth="basic")

    @router.get("/klarna/payments/v1/sessions/{session_id}")
    async def klarna_get_session(session_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                session = runtime.state.resources["klarna"]["sessions"].get(session_id)
                order = runtime.state.resources["klarna"]["orders"].get(session_id)
            resource = order or session
            return (resource, 200, None) if resource else ({"error_code": "NOT_FOUND"}, 404, None)

        return await execute(request, "klarna", "get_session", action, auth="basic")

    @router.post("/klarna/payments/v1/authorizations/{authorization_token}/order")
    async def klarna_create_order(authorization_token: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                order_id = runtime.state.next_id("klarna-order")
                order = {
                    "order_id": order_id,
                    "session_id": authorization_token,
                    "status": "completed",
                    "fraud_status": "ACCEPTED",
                    **data,
                }
                runtime.state.resources["klarna"]["orders"][authorization_token] = order
                runtime.state.resources["klarna"]["orders"][order_id] = order
                session = runtime.state.resources["klarna"]["sessions"].get(authorization_token)
                if session:
                    session["status"] = "completed"
            return order, 200, data

        return await execute(request, "klarna", "create_order", action, auth="basic")

    @router.post("/klarna/ordermanagement/v1/orders/{order_id}/captures")
    async def klarna_capture_order(order_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                capture_id = runtime.state.next_id("klarna-capture")
                capture = {
                    "capture_id": capture_id,
                    "order_id": order_id,
                    "status": "captured",
                    **data,
                }
                runtime.state.resources["klarna"]["captures"][capture_id] = capture
            return capture, 201, data

        return await execute(request, "klarna", "capture_order", action, auth="basic")

    @router.post("/heylight/api/auth/v1/token/")
    async def heylight_token(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            if not data.get("api_key"):
                return {"detail": "api_key is required"}, 401, data
            async with runtime.state.lock:
                token_id = runtime.state.next_id("heylight-token")
                runtime.state.resources["heylight"]["tokens"][token_id] = {"id": token_id}
            return {"token": token_id, "expires_in": 86400}, 200, data

        return await execute(request, "heylight", "create_access_token", action, auth=None)

    @router.post("/heylight/api/checkout/v1/payment-link/")
    async def heylight_payment_link(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                reference = data.get("order_reference") or runtime.state.next_id("heylight-payment")
                link = {
                    "id": reference,
                    "reference": reference,
                    "status": "pending",
                    "url": f"https://example.invalid/heylight/pay/{reference}",
                    "redirect_url": f"https://example.invalid/heylight/pay/{reference}",
                    **data,
                }
                runtime.state.resources["heylight"]["payment_links"][reference] = link
            return link, 201, data

        return await execute(request, "heylight", "create_payment_link", action)

    @router.post("/monerium/orders")
    async def monerium_create_order(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                order_id = runtime.state.next_id("monerium-order")
                order = {"id": order_id, "status": "placed", "state": "pending", **data}
                runtime.state.resources["monerium"]["orders"][order_id] = order
            return order, 201, data

        return await execute(request, "monerium", "create_order", action)

    @router.get("/monerium/orders/{order_id}")
    async def monerium_get_order(order_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                order = runtime.state.resources["monerium"]["orders"].get(order_id)
                if order:
                    order["state"] = "processed"
                    order["status"] = "completed"
            return (order, 200, None) if order else ({"error": "not_found"}, 404, None)

        return await execute(request, "monerium", "get_order", action)

    @router.post("/mollie/v2/payments")
    async def mollie_create_payment(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                payment_id = runtime.state.next_id("mollie-payment")
                payment = {
                    "resource": "payment",
                    "id": payment_id,
                    "mode": "test",
                    "status": "paid",
                    "isCancelable": False,
                    **data,
                }
                runtime.state.resources["mollie"]["payments"][payment_id] = payment
            return payment, 201, data

        return await execute(request, "mollie", "create_payment", action)

    @router.get("/mollie/v2/payments/{payment_id}")
    async def mollie_get_payment(payment_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                payment = runtime.state.resources["mollie"]["payments"].get(payment_id)
            return (
                (payment, 200, None)
                if payment
                else ({"status": 404, "title": "Not Found"}, 404, None)
            )

        return await execute(request, "mollie", "get_payment", action)

    return router
