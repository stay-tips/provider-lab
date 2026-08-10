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
    router = APIRouter(tags=["Channel management and communications"])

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
        prefix = {"bearer": "Bearer ", "basic": "Basic "}.get(auth)
        if prefix and not authorization.startswith(prefix):
            return await auth_error(
                runtime,
                request,
                capture,
                provider=provider,
                operation=operation,
                body={"error": "unauthorized", "message": f"{prefix.strip()} auth required"},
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

    async def create_resource(
        request: Request, provider: str, operation: str, collection: str, namespace: str
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                resource_id = runtime.state.next_id(namespace)
                resource = {"id": resource_id, **data}
                runtime.state.resources[provider][collection][resource_id] = resource
            return resource, 201, data

        return await execute(request, provider, operation, action)

    async def update_resource(
        resource_id: str,
        request: Request,
        operation: str,
        collection: str,
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                resource = runtime.state.resources["ciaobooking"][collection].get(resource_id)
                if resource:
                    resource.update(data)
            return (resource, 200, data) if resource else ({"error": "not_found"}, 404, data)

        return await execute(request, "ciaobooking", operation, action)

    @router.get("/ciaobooking/v1/ping")
    async def ciaobooking_ping(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return {"status": "ok"}, 200, None

        return await execute(request, "ciaobooking", "health_check", action)

    @router.post("/ciaobooking/v1/properties")
    async def ciaobooking_create_property(request: Request) -> Response:
        return await create_resource(
            request, "ciaobooking", "create_property", "properties", "ciaobooking-property"
        )

    @router.put("/ciaobooking/v1/properties/{resource_id}")
    async def ciaobooking_update_property(resource_id: str, request: Request) -> Response:
        return await update_resource(resource_id, request, "update_property", "properties")

    @router.post("/ciaobooking/v1/room-types")
    async def ciaobooking_create_room(request: Request) -> Response:
        return await create_resource(
            request, "ciaobooking", "create_room_type", "room_types", "ciaobooking-room"
        )

    @router.put("/ciaobooking/v1/room-types/{resource_id}")
    async def ciaobooking_update_room(resource_id: str, request: Request) -> Response:
        return await update_resource(resource_id, request, "update_room_type", "room_types")

    @router.post("/ciaobooking/v1/rate-plans")
    async def ciaobooking_create_rate_plan(request: Request) -> Response:
        return await create_resource(
            request, "ciaobooking", "create_rate_plan", "rate_plans", "ciaobooking-rate-plan"
        )

    @router.put("/ciaobooking/v1/rate-plans/{resource_id}")
    async def ciaobooking_update_rate_plan(resource_id: str, request: Request) -> Response:
        return await update_resource(resource_id, request, "update_rate_plan", "rate_plans")

    async def push_ari(request: Request, collection: str, operation: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            entries = data.get("entries", data if isinstance(data, list) else [data])
            async with runtime.state.lock:
                runtime.state.resources["ciaobooking"][collection].extend(entries)
            return {"status": "accepted", "entries": len(entries)}, 202, data

        return await execute(request, "ciaobooking", operation, action)

    @router.post("/ciaobooking/v1/availability")
    async def ciaobooking_push_availability(request: Request) -> Response:
        return await push_ari(request, "availability", "push_availability")

    @router.post("/ciaobooking/v1/restrictions")
    async def ciaobooking_push_restrictions(request: Request) -> Response:
        return await push_ari(request, "restrictions", "push_restrictions")

    @router.get("/ciaobooking/v1/availability/{room_id}")
    async def ciaobooking_get_availability(room_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                entries = [
                    entry
                    for entry in runtime.state.resources["ciaobooking"]["availability"]
                    if entry.get("room_id") == room_id or entry.get("room_type_id") == room_id
                ]
            return (
                {
                    "room_id": room_id,
                    "date_from": request.query_params.get("date_from"),
                    "date_to": request.query_params.get("date_to"),
                    "entries": entries,
                },
                200,
                None,
            )

        return await execute(request, "ciaobooking", "get_availability", action)

    @router.post("/twilio/2010-04-01/Accounts/{account_sid}/Messages.json")
    async def twilio_send_message(account_sid: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            form = dict(parse_qsl((await request.body()).decode("utf-8")))
            async with runtime.state.lock:
                sid = runtime.state.next_id("SM")
                message = {
                    "sid": sid,
                    "account_sid": account_sid,
                    "to": form.get("To", ""),
                    "from": form.get("From", ""),
                    "body": form.get("Body", ""),
                    "status": "queued",
                    "direction": "outbound-api",
                }
                runtime.state.resources["twilio"]["messages"][sid] = message
            return message, 201, form

        return await execute(request, "twilio", "send_message", action, auth="basic")

    @router.get("/twilio/2010-04-01/Accounts/{account_sid}/Messages/{sid}.json")
    async def twilio_get_message(account_sid: str, sid: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                message = runtime.state.resources["twilio"]["messages"].get(sid)
                if message and message["account_sid"] == account_sid:
                    message["status"] = "delivered"
                else:
                    message = None
            return (
                (message, 200, None)
                if message
                else ({"code": 20404, "message": "Not Found"}, 404, None)
            )

        return await execute(request, "twilio", "get_message", action, auth="basic")

    @router.post("/whatsapp/v21.0/{phone_number_id}/messages")
    async def whatsapp_send_message(phone_number_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                message_id = runtime.state.next_id("wamid")
                runtime.state.resources["meta-whatsapp"]["messages"][message_id] = {
                    "id": message_id,
                    "phone_number_id": phone_number_id,
                    **data,
                }
            return (
                {
                    "messaging_product": "whatsapp",
                    "contacts": [{"input": data.get("to", ""), "wa_id": data.get("to", "")}],
                    "messages": [{"id": message_id}],
                },
                200,
                data,
            )

        return await execute(request, "meta-whatsapp", "send_message", action)

    @router.post("/slack/webhook/{path:path}")
    async def slack_webhook(path: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            data = await payload(request)
            async with runtime.state.lock:
                delivery_id = runtime.state.next_id("slack-delivery")
                runtime.state.resources["slack"]["deliveries"][delivery_id] = {
                    "id": delivery_id,
                    "path": path,
                    "payload": data,
                }
            return {"ok": True}, 200, data

        return await execute(request, "slack", "send_webhook", action, auth=None)

    return router
