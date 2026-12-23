from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.providers.channex.channels import (
    not_found,
    register_airbnb_consent_page,
    register_channel_routes,
    success_message,
    validation_error,
)
from provider_lab.runtime import Runtime

#: JSON:API ``type`` per collection, as Channex staging answers (verified 2026-12-23, STA-51).
RESOURCE_TYPES = {
    "properties": "property",
    "room_types": "room_type",
    "rate_plans": "rate_plan",
    "taxes": "tax",
    "tax_sets": "tax_set",
    "hotel_policies": "hotel_policy",
    "cancellation_policies": "cancellation_policy",
    "groups": "group",
}
#: Request attributes Channex returns as ``relationships`` instead of ``attributes``.
RELATIONSHIP_FIELDS = {"property_id": "property", "room_type_id": "room_type"}
#: Collections whose answer carries no ``relationships`` (the link is not echoed at all).
WITHOUT_RELATIONSHIPS = {"hotel_policies", "cancellation_policies", "groups", "properties"}
#: Request attributes Channex accepts but does not return on that resource.
NOT_RETURNED = {
    "properties": {"facilities"},
    "rate_plans": {
        "cancellation_policy_logic",
        "cancellation_policy_deadline",
        "cancellation_policy_deadline_type",
        "cancellation_policy_mode",
        "cancellation_policy_penalty",
        "guarantee_payment_policy",
        "_tax_info",
    },
}
#: Attributes Channex refuses when blank (422 ``validation_error``).
REQUIRED = {"properties": ("title",)}
ONE_TIME_TOKEN_MESSAGE = (
    "You have successfully received a one-time token! Use it to exchange to a JWT"
)


def blank_to_null(value: Any) -> Any:
    """Channex stores blank strings as ``null`` (``phone: ""`` comes back as ``null``)."""
    if isinstance(value, str) and value == "":
        return None
    if isinstance(value, dict):
        return {key: blank_to_null(child) for key, child in value.items()}
    return value


def rate_as_decimal(rate: Any) -> Any:
    """Rate plan option rates are sent in minor units (10000) and returned as "100.00"."""
    if isinstance(rate, int) and not isinstance(rate, bool):
        return f"{rate / 100:.2f}"
    return rate


def related_property(item: dict[str, Any]) -> str | None:
    relationship = item.get("relationships", {}).get("property", {}).get("data") or {}
    return relationship.get("id") or item.get("attributes", {}).get("property_id")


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
                    body={"errors": {"code": "unauthorized", "title": "Unauthorized"}},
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

    def apply_attributes(resource: str, stored: dict[str, Any], sent: dict[str, Any]) -> None:
        """Merge request attributes the way Channex answers: blanks become null, links move to
        ``relationships``, option rates become decimal strings, ignored fields are dropped."""
        ignored = NOT_RETURNED.get(resource, set())
        for key, value in sent.items():
            if key in RELATIONSHIP_FIELDS:
                if resource not in WITHOUT_RELATIONSHIPS and value:
                    kind = RELATIONSHIP_FIELDS[key]
                    stored.setdefault("relationships", {})[kind] = {
                        "data": {"id": value, "type": kind}
                    }
                continue
            if key in ignored or key == "id":
                continue
            if key == "cancellation_policy_penalty" and isinstance(value, int | float):
                value = str(value)  # staging returns the penalty as a string ("0")
            if key == "options" and isinstance(value, list):
                value = [
                    {**option, "rate": rate_as_decimal(option.get("rate"))}
                    if isinstance(option, dict)
                    else option
                    for option in value
                ]
            stored["attributes"][key] = blank_to_null(value)

    def missing_required(resource: str, attributes: dict[str, Any]) -> dict[str, list[str]]:
        return {
            name: ["can't be blank"]
            for name in REQUIRED.get(resource, ())
            if not str(attributes.get(name) or "").strip()
        }

    async def create_resource(
        request: Request, operation: str, resource: str, wrapper: str, namespace: str
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            attributes = payload.get(wrapper, {})
            if details := missing_required(resource, attributes):
                return validation_error(details), 422, payload
            async with runtime.state.lock:
                resource_id = attributes.get("id") or runtime.state.next_id(namespace)
                stored = item(RESOURCE_TYPES[resource], resource_id, {"id": resource_id})
                apply_attributes(resource, stored, attributes)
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
                    return not_found(), 404, payload
                apply_attributes(resource, existing, attributes)
                stored = existing
            return {"data": stored}, 200, payload

        return await execute(request, operation, action)

    async def list_resource(request: Request, operation: str, resource: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                values = list(runtime.state.resources["channex"][resource].values())
            property_filter = request.query_params.get("filter[property_id]")
            if property_filter:
                values = [value for value in values if related_property(value) == property_filter]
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
        """ARI updates are queued by Channex: the answer is one ``task`` per request."""

        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            values = payload.get("values", [])
            async with runtime.state.lock:
                runtime.state.resources["channex"][resource].extend(values)
                task_id = runtime.state.next_id("chx-task")
            body = {"data": [{"id": task_id, "type": "task"}], **success_message()}
            return body, 200, payload

        return await execute(request, operation, action)

    @router.post("/restrictions")
    async def push_restrictions(request: Request) -> Response:
        return await push_values(request, "push_restrictions", "restrictions")

    @router.post("/availability")
    async def push_availability(request: Request) -> Response:
        return await push_values(request, "push_availability", "availability")

    @router.get("/availability")
    async def get_availability(request: Request) -> Response:
        """``{"data": {room_type_id: {date: availability}}}``, last pushed value per day."""

        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                values = list(runtime.state.resources["channex"]["availability"])
            query = request.query_params
            property_filter = query.get("filter[property_id]")
            low = query.get("filter[date][gte]") or query.get("filter[date]")
            high = query.get("filter[date][lte]") or query.get("filter[date]")
            grid: dict[str, dict[str, Any]] = {}
            for value in values:
                room_type = value.get("room_type_id")
                start, end = value.get("date_from") or value.get("date"), value.get("date_to")
                if not room_type or not start:
                    continue
                if property_filter and value.get("property_id") != property_filter:
                    continue
                day, last = date.fromisoformat(start), date.fromisoformat(end or start)
                while day <= last:
                    key = day.isoformat()
                    if (not low or key >= low) and (not high or key <= high):
                        grid.setdefault(room_type, {})[key] = value.get("availability")
                    day += timedelta(days=1)
            return {"data": grid}, 200, None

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
                resources = runtime.state.resources["channex"]
                if group_id not in resources["groups"]:
                    return not_found(), 404, None
                members = resources.setdefault("group_properties", {}).setdefault(group_id, [])
                if property_id in members:
                    message = "Only one GroupProperty entity per Group and Property pair allowed!"
                    return validation_error({"property_id": [message]}), 422, None
                members.append(property_id)
            return success_message(), 200, None

        return await execute(request, "add_property_to_group", action)

    @router.post("/auth/one_time_token")
    async def create_one_time_token(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            async with runtime.state.lock:
                token = runtime.state.next_id("chx-token")
            body = {"data": {"token": token}, "meta": {"message": ONE_TIME_TOKEN_MESSAGE}}
            return body, 200, payload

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
                return not_found(), 404, None
            return {"data": thread}, 200, None

        return await execute(request, "get_message_thread", action)

    @router.get("/message_threads/{thread_id}/messages")
    async def list_thread_messages(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = runtime.state.resources["channex"]["message_threads"].get(thread_id)
            if thread is None:
                return not_found(), 404, None
            messages = thread.get("messages", [])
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
                    return not_found(), 404, None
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
                    return not_found(), 404, None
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
