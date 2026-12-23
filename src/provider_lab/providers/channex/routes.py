from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.providers.channex.channels import (
    not_found,
    register_airbnb_consent_page,
    register_channel_routes,
)
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/channex/api/v1", tags=["Channex"])

    async def prepare(
        request: Request, operation: str
    ) -> tuple[TrafficCapture, Response | None, str | None, int]:
        capture = TrafficCapture()
        if not request.headers.get("user-api-key"):
            return (
                capture,
                await auth_error(
                    runtime,
                    request,
                    capture,
                    provider="channex",
                    operation=operation,
                    body={"errors": [{"code": "unauthorized", "title": "API key required"}]},
                ),
                None,
                1,
            )
        fault, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="channex",
            operation=operation,
        )
        return capture, fault, rule_id, attempt

    async def execute(
        request: Request,
        operation: str,
        action: Callable[[], Awaitable[tuple[Any, int, Any]]],
    ) -> Response:
        capture, early, rule_id, attempt = await prepare(request, operation)
        if early is not None:
            return early
        body, status, request_body = await action()
        return await record_json(
            runtime,
            request,
            capture,
            provider="channex",
            operation=operation,
            body=body,
            status=status,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    def item(resource_type: str, resource_id: str, attributes: dict[str, Any]) -> dict[str, Any]:
        return {"id": resource_id, "type": resource_type, "attributes": attributes}

    async def create_resource(
        request: Request, operation: str, resource: str, wrapper: str, namespace: str
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            attributes = payload.get(wrapper, {})
            async with runtime.state.lock:
                resource_id = attributes.get("id") or runtime.state.next_id(namespace)
                stored = item(resource, resource_id, attributes)
                runtime.state.resources["channex"][resource][resource_id] = stored
            return {"data": stored}, 201, payload

        return await execute(request, operation, action)

    async def update_resource(
        request: Request,
        operation: str,
        resource: str,
        wrapper: str,
        resource_id: str,
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            attributes = payload.get(wrapper, {})
            async with runtime.state.lock:
                existing = runtime.state.resources["channex"][resource].get(resource_id)
                if existing is None:
                    return {"errors": [{"code": "not_found"}]}, 404, payload
                existing["attributes"].update(attributes)
                stored = existing
            return {"data": stored}, 200, payload

        return await execute(request, operation, action)

    async def list_resource(request: Request, operation: str, resource: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                values = list(runtime.state.resources["channex"][resource].values())
            property_filter = request.query_params.get("filter[property_id]")
            if property_filter:
                values = [
                    value
                    for value in values
                    if value.get("attributes", {}).get("property_id") == property_filter
                ]
            return {"data": values, "meta": {"total": len(values)}}, 200, None

        return await execute(request, operation, action)

    @router.post("/properties")
    async def create_property(request: Request) -> Response:
        return await create_resource(
            request, "create_property", "properties", "property", "chx-property"
        )

    @router.put("/properties/{resource_id}")
    async def update_property(resource_id: str, request: Request) -> Response:
        return await update_resource(
            request, "update_property", "properties", "property", resource_id
        )

    @router.get("/properties")
    async def list_properties(request: Request) -> Response:
        return await list_resource(request, "list_properties", "properties")

    @router.post("/room_types")
    async def create_room_type(request: Request) -> Response:
        return await create_resource(
            request, "create_room_type", "room_types", "room_type", "chx-room"
        )

    @router.put("/room_types/{resource_id}")
    async def update_room_type(resource_id: str, request: Request) -> Response:
        return await update_resource(
            request, "update_room_type", "room_types", "room_type", resource_id
        )

    @router.post("/rate_plans")
    async def create_rate_plan(request: Request) -> Response:
        return await create_resource(
            request, "create_rate_plan", "rate_plans", "rate_plan", "chx-rate"
        )

    @router.put("/rate_plans/{resource_id}")
    async def update_rate_plan(resource_id: str, request: Request) -> Response:
        return await update_resource(
            request, "update_rate_plan", "rate_plans", "rate_plan", resource_id
        )

    @router.post("/taxes")
    async def create_tax(request: Request) -> Response:
        return await create_resource(request, "create_tax", "taxes", "tax", "chx-tax")

    @router.post("/tax_sets")
    async def create_tax_set(request: Request) -> Response:
        return await create_resource(
            request, "create_tax_set", "tax_sets", "tax_set", "chx-tax-set"
        )

    @router.get("/tax_sets")
    async def list_tax_sets(request: Request) -> Response:
        return await list_resource(request, "list_tax_sets", "tax_sets")

    async def push_values(request: Request, operation: str, resource: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            values = payload.get("values", [])
            async with runtime.state.lock:
                runtime.state.resources["channex"][resource].extend(values)
            return {"data": values, "meta": {"accepted": len(values)}}, 200, payload

        return await execute(request, operation, action)

    @router.post("/restrictions")
    async def push_restrictions(request: Request) -> Response:
        return await push_values(request, "push_restrictions", "restrictions")

    @router.post("/availability")
    async def push_availability(request: Request) -> Response:
        return await push_values(request, "push_availability", "availability")

    @router.get("/availability")
    async def get_availability(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                values = list(runtime.state.resources["channex"]["availability"])
            return {"data": values, "meta": {"total": len(values)}}, 200, None

        return await execute(request, "get_availability", action)

    @router.post("/hotel_policies")
    async def create_hotel_policy(request: Request) -> Response:
        return await create_resource(
            request, "create_hotel_policy", "hotel_policies", "hotel_policy", "chx-hotel-policy"
        )

    @router.put("/hotel_policies/{resource_id}")
    async def update_hotel_policy(resource_id: str, request: Request) -> Response:
        return await update_resource(
            request, "update_hotel_policy", "hotel_policies", "hotel_policy", resource_id
        )

    @router.post("/cancellation_policies")
    async def create_cancellation_policy(request: Request) -> Response:
        return await create_resource(
            request,
            "create_cancellation_policy",
            "cancellation_policies",
            "cancellation_policy",
            "chx-cancel-policy",
        )

    @router.put("/cancellation_policies/{resource_id}")
    async def update_cancellation_policy(resource_id: str, request: Request) -> Response:
        return await update_resource(
            request,
            "update_cancellation_policy",
            "cancellation_policies",
            "cancellation_policy",
            resource_id,
        )

    @router.get("/property_facilities")
    async def list_property_facilities(request: Request) -> Response:
        return await list_resource(request, "list_property_facilities", "property_facilities")

    @router.post("/groups")
    async def create_group(request: Request) -> Response:
        return await create_resource(request, "create_group", "groups", "group", "chx-group")

    @router.put("/groups/{resource_id}")
    async def update_group(resource_id: str, request: Request) -> Response:
        return await update_resource(request, "update_group", "groups", "group", resource_id)

    @router.post("/groups/{group_id}/properties/{property_id}")
    async def add_property_to_group(group_id: str, property_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                group = runtime.state.resources["channex"]["groups"].get(group_id)
                if group is None:
                    return {"errors": [{"code": "not_found"}]}, 404, None
                properties = group["attributes"].setdefault("property_ids", [])
                if property_id not in properties:
                    properties.append(property_id)
            return {"data": group}, 200, None

        return await execute(request, "add_property_to_group", action)

    @router.post("/auth/one_time_token")
    async def create_one_time_token(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            async with runtime.state.lock:
                token = runtime.state.next_id("chx-token")
            return {"data": {"token": token, "expires_in": 900}}, 201, payload

        return await execute(request, "create_one_time_token", action)

    @router.get("/message_threads")
    async def list_message_threads(request: Request) -> Response:
        return await list_resource(request, "list_message_threads", "message_threads")

    @router.get("/message_threads/{thread_id}")
    async def get_message_thread(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = runtime.state.resources["channex"]["message_threads"].get(thread_id)
            if thread is None:
                return {"errors": [{"code": "not_found"}]}, 404, None
            return {"data": thread}, 200, None

        return await execute(request, "get_message_thread", action)

    @router.get("/message_threads/{thread_id}/messages")
    async def list_thread_messages(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = runtime.state.resources["channex"]["message_threads"].get(thread_id)
                messages = thread.get("messages", []) if thread else []
            return {"data": messages, "meta": {"total": len(messages)}}, 200, None

        return await execute(request, "list_thread_messages", action)

    @router.post("/message_threads/{thread_id}/messages")
    async def send_message(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            async with runtime.state.lock:
                threads = runtime.state.resources["channex"]["message_threads"]
                thread = threads.setdefault(
                    thread_id,
                    item("message_thread", thread_id, {"is_closed": False}),
                )
                message_id = runtime.state.next_id("chx-message")
                message = item("message", message_id, payload.get("message", {}))
                thread.setdefault("messages", []).append(message)
            return {"data": message}, 201, payload

        return await execute(request, "send_message", action)

    async def mutate_thread(request: Request, thread_id: str, operation: str, key: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = runtime.state.resources["channex"]["message_threads"].get(thread_id)
                if thread is None:
                    return {"errors": [{"code": "not_found"}]}, 404, None
                thread["attributes"][key] = True
            return {"data": thread}, 200, None

        return await execute(request, operation, action)

    @router.post("/message_threads/{thread_id}/close")
    async def close_thread(thread_id: str, request: Request) -> Response:
        return await mutate_thread(request, thread_id, "close_thread", "is_closed")

    @router.post("/message_threads/{thread_id}/no_reply_needed")
    async def mark_no_reply(thread_id: str, request: Request) -> Response:
        return await mutate_thread(request, thread_id, "mark_no_reply", "no_reply_needed")

    @router.get("/booking_revisions/feed")
    async def booking_revision_feed(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                revisions = [
                    value
                    for value in runtime.state.resources["channex"]["booking_revisions"].values()
                    if not value.get("acked")
                ]
            return {"data": revisions, "meta": {"total": len(revisions)}}, 200, None

        return await execute(request, "booking_revision_feed", action)

    @router.post("/booking_revisions/{revision_id}/ack")
    async def ack_booking_revision(revision_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                revision = runtime.state.resources["channex"]["booking_revisions"].get(revision_id)
                if revision is None:
                    return {"errors": [{"code": "not_found"}]}, 404, None
                revision["acked"] = True
            return {"data": revision}, 200, None

        return await execute(request, "ack_booking_revision", action)

    @router.get("/booking_revisions/{revision_id}")
    async def get_booking_revision(revision_id: str, request: Request) -> Response:
        return await get_resource(request, "get_booking_revision", "booking_revisions", revision_id)

    @router.get("/properties/{resource_id}")
    async def get_property(resource_id: str, request: Request) -> Response:
        return await get_resource(request, "get_property", "properties", resource_id)

    @router.get("/rate_plans/{resource_id}")
    async def get_rate_plan(resource_id: str, request: Request) -> Response:
        return await get_resource(request, "get_rate_plan", "rate_plans", resource_id)

    @router.delete("/rate_plans/{resource_id}")
    async def delete_rate_plan(resource_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                removed = runtime.state.resources["channex"]["rate_plans"].pop(resource_id, None)
            if removed is None:
                return not_found(), 404, None
            return {"meta": {"message": "Success"}}, 200, None

        return await execute(request, "delete_rate_plan", action)

    async def get_resource(
        request: Request, operation: str, resource: str, resource_id: str
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                found = runtime.state.resources["channex"][resource].get(resource_id)
            if found is None:
                return not_found(), 404, None
            return {"data": found}, 200, None

        return await execute(request, operation, action)

    register_channel_routes(router, runtime, execute)

    outer = APIRouter()
    outer.include_router(router)
    register_airbnb_consent_page(outer, runtime)
    return outer
