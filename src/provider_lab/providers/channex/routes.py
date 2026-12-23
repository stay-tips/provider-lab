"""Channex API v1 as served by the Lab: the whole property and the areas around it.

Areas (STA-54): property sections (Edit, Content, Settings, Policies, Tax Sets, Taxes,
Webhooks) and its deletion; room types and rate plans; ARI (availability, restrictions and
prices, written and read by date range); applications (Messages installation) and the message
threads; groups; channels (``channels.py``). Shapes and errors follow Channex staging as measured
by ``scripts/verify_live.py --live``; resource models are in ``model.py``.
"""

import copy
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.providers.channex import model
from provider_lab.providers.channex.channels import (
    register_airbnb_consent_page,
    register_channel_routes,
)
from provider_lab.providers.channex.model import (
    LAB_USER,
    bad_request,
    error,
    forbidden,
    link,
    not_found,
    short,
    success,
    validation_error,
)
from provider_lab.runtime import Runtime

ONE_TIME_TOKEN_MESSAGE = (
    "You have successfully received a one-time token! Use it to exchange to a JWT"
)
#: Collections removed together with their property (a later read answers 403, as staging).
PROPERTY_CHILDREN = (
    "room_types",
    "rate_plans",
    "taxes",
    "tax_sets",
    "hotel_policies",
    "cancellation_policies",
    "photos",
    "webhooks",
)
#: ``filter[restrictions]`` names and the order staging answers them in.
RESTRICTION_FIELDS = (
    "min_stay_through",
    "availability",
    "closed_to_arrival",
    "closed_to_departure",
    "max_stay",
    "min_stay_arrival",
    "rate",
    "stop_sell",
    "availability_offset",
    "max_availability",
)
NON_NEGATIVE = ("availability", "max_stay", "availability_offset", "max_availability")
AT_LEAST_ONE = ("min_stay_arrival", "min_stay_through", "min_stay")

Action = Callable[[], Awaitable[tuple[Any, int, Any]]]


async def json_body(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError:
        return {}


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/channex/api/v1", tags=["Channex"])

    def state() -> dict[str, Any]:
        return runtime.state.resources["channex"]

    def store(collection: str) -> dict[str, Any]:
        return state().setdefault(collection, {})

    def timestamp() -> str:
        return runtime.state.clock.now().replace(tzinfo=None).isoformat(timespec="microseconds")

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
                    body=error("unauthorized", "Unauthorized"),
                ),
                None,
                1,
            )
        fault, rule_id, attempt = await apply_fault(
            runtime, request, capture, provider="channex", operation=operation
        )
        return capture, fault, rule_id, attempt

    async def execute(request: Request, operation: str, action: Action) -> Response:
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

    # -- Views ----------------------------------------------------------------------------------

    def property_of(resource: dict[str, Any]) -> str | None:
        links = resource.get("links") or {}
        if links.get("property"):
            return links["property"]
        relationship = (resource.get("relationships") or {}).get("property", {}).get("data") or {}
        return relationship.get("id") or (resource.get("attributes") or {}).get("property_id")

    def children(collection: str, property_id: str) -> list[dict[str, Any]]:
        return [r for r in store(collection).values() if property_of(r) == property_id]

    def photos_of(property_id: str, room_type_id: str | None) -> list[dict[str, Any]]:
        return [
            copy.deepcopy(p["attributes"])
            for p in store("photos").values()
            if p["attributes"]["property_id"] == property_id
            and p["attributes"]["room_type_id"] == room_type_id
        ]

    def groups_of(property_id: str) -> list[str]:
        return [g for g, members in store("group_properties").items() if property_id in members]

    def view(collection: str, resource: dict[str, Any], *, single: bool = True) -> dict[str, Any]:
        attributes = copy.deepcopy(resource["attributes"])
        doc: dict[str, Any] = {
            "attributes": attributes,
            "id": resource["id"],
            "type": resource["type"],
        }
        links = resource.get("links") or {}
        if collection == "properties":
            attributes["content"]["photos"] = photos_of(resource["id"], None)
            groups = [store("groups")[g] for g in groups_of(resource["id"]) if g in store("groups")]
            relationships: dict[str, Any] = {
                "users": {"data": [copy.deepcopy(LAB_USER)]},
                "groups": {"data": [short(g) for g in groups]},
            }
            if single:
                for kind in ("hotel_policies", "cancellation_policies", "tax_sets"):
                    relationships[kind] = {
                        "data": [short(r) for r in children(kind, resource["id"])]
                    }
            doc["relationships"] = relationships
        elif collection == "groups":
            members = store("group_properties").get(resource["id"], [])
            doc["relationships"] = {
                "users": {"data": [copy.deepcopy(LAB_USER)]},
                "properties": {
                    "data": [
                        short(store("properties")[p]) for p in members if p in store("properties")
                    ]
                },
            }
        elif collection == "room_types":
            attributes["content"]["photos"] = photos_of(links.get("property"), resource["id"])
            doc["relationships"] = {
                "property": link("property", links.get("property")),
                "facilities": {
                    "data": [{"id": f, "type": "facility"} for f in links.get("facilities", [])]
                },
            }
        elif collection == "rate_plans":
            doc["relationships"] = {
                "property": link("property", links.get("property")),
                "room_type": link("room_type", links.get("room_type")),
            }
        elif collection == "taxes":
            doc["relationships"] = {"property": link("property", links.get("property"))}
        elif collection == "cancellation_policies" and not single:
            attributes["associated_rate_plan_ids"] = None  # the list leaves it out (staging)
        elif collection == "tax_sets":
            taxes = [store("taxes")[t] for t in links.get("taxes", []) if t in store("taxes")]
            attributes["taxes"] = [model.embedded_tax(t) for t in taxes]
            doc["relationships"] = {"property": link("property", links.get("property"))}
        elif collection == "webhooks":
            doc["relationships"] = {
                "property": link("property", links.get("property")),
                "billing_account": link("billing_account", model.BILLING_ACCOUNT_ID),
                "organization": link("organization", model.ORGANIZATION_ID),
            }
        return doc

    LIST_ORDER = {
        "photos": ("inserted_at", "asc"),
        "webhooks": ("inserted_at", "desc"),
        "message_threads": ("last_message_received_at", "desc"),
    }

    def page(
        request: Request,
        items: list[dict[str, Any]],
        order: tuple[str, str] = ("title", "asc"),
        *,
        presorted: bool = False,
    ) -> tuple[dict[str, Any], int]:
        """Channex pagination: ``pagination[page]`` (1..), ``pagination[limit]`` (default 10)."""
        query = request.query_params
        raw_page, raw_limit = (
            query.get("pagination[page]", "1"),
            query.get("pagination[limit]", "10"),
        )
        if not (raw_page.isdigit() and raw_limit.isdigit() and int(raw_page) >= 1):
            return bad_request({"pagination": ["is invalid"]}), 422
        number, limit = int(raw_page), max(1, min(int(raw_limit), 100))
        order_by, direction = order
        if not presorted and order_by == "title":
            items = sorted(items, key=lambda d: str(d["attributes"].get("title") or "").lower())
        elif not presorted and direction == "desc":
            items = list(reversed(items))
        meta = {
            "total": len(items),
            "limit": limit,
            "order_by": order_by,
            "page": number,
            "order_direction": direction,
        }
        start = (number - 1) * limit
        return {"data": items[start : start + limit], "meta": meta}, 200

    def gone(resource_id: str) -> bool:
        return resource_id in state().setdefault("removed_with_property", {})

    def find(collection: str, resource_id: str) -> tuple[dict[str, Any] | None, Any, int]:
        """The resource, or the error body and status Channex answers for its id."""
        found = store(collection).get(resource_id)
        if found is not None:
            return found, None, 200
        if gone(resource_id):
            return None, forbidden(), 403
        return None, not_found(), 404

    # -- Generic CRUD -------------------------------------------------------------------------

    def collection_routes(
        collection: str,
        wrapper: str,
        singular: str,
        *,
        create: Callable[[dict[str, Any]], tuple[dict[str, Any] | None, Any, int]],
        update: Callable[[dict[str, Any], dict[str, Any]], tuple[Any, int] | None],
        delete: Callable[[dict[str, Any]], tuple[Any, int] | None] | None = None,
        after_create: Callable[[dict[str, Any]], None] | None = None,
        list_filter: Callable[[dict[str, Any], Request], bool] | None = None,
    ) -> None:
        @router.get(f"/{collection}", name=f"list_{collection}")
        async def list_items(request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                async with runtime.state.lock:
                    property_id = request.query_params.get("filter[property_id]")
                    items = [
                        r
                        for r in store(collection).values()
                        if (
                            not property_id
                            or property_of(r) == property_id
                            or (collection == "properties" and r["id"] == property_id)
                        )
                        and (list_filter is None or list_filter(r, request))
                    ]
                    views = [view(collection, r, single=False) for r in items]
                body, status = page(request, views, LIST_ORDER.get(collection, ("title", "asc")))
                return body, status, None

            return await execute(request, f"list_{collection}", action)

        @router.get(f"/{collection}/{{resource_id}}", name=f"get_{singular}")
        async def get_item(resource_id: str, request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                async with runtime.state.lock:
                    found, failure, status = find(collection, resource_id)
                    if found is None:
                        return failure, status, None
                    return {"data": view(collection, found)}, 200, None

            return await execute(request, f"get_{singular}", action)

        @router.post(f"/{collection}", name=f"create_{singular}")
        async def create_item(request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                payload = await json_body(request)
                sent = payload.get(wrapper) if isinstance(payload, dict) else None
                if not isinstance(sent, dict):
                    sent = {}
                async with runtime.state.lock:
                    created, failure, status = create(sent)
                    if created is None:
                        return failure, status, payload
                    store(collection)[created["id"]] = created
                    answer = {"data": view(collection, created)}
                    if after_create is not None:
                        after_create(created)
                    return answer, 201, payload

            return await execute(request, f"create_{singular}", action)

        @router.put(f"/{collection}/{{resource_id}}", name=f"update_{singular}")
        async def update_item(resource_id: str, request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                payload = await json_body(request)
                sent = payload.get(wrapper) if isinstance(payload, dict) else None
                async with runtime.state.lock:
                    found, failure, status = find(collection, resource_id)
                    if found is None:
                        return failure, status, payload
                    refused = update(found, sent if isinstance(sent, dict) else {})
                    if refused is not None:
                        return refused[0], refused[1], payload
                    return {"data": view(collection, found)}, 200, payload

            return await execute(request, f"update_{singular}", action)

        @router.delete(f"/{collection}/{{resource_id}}", name=f"delete_{singular}")
        async def delete_item(resource_id: str, request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                async with runtime.state.lock:
                    found, failure, status = find(collection, resource_id)
                    if found is None:
                        return failure, status, None
                    if delete is not None:
                        refused = delete(found)
                        if refused is not None:
                            return refused[0], refused[1], None
                    store(collection).pop(resource_id, None)
                return success(), 200, None

            return await execute(request, f"delete_{singular}", action)

    def new_id(namespace: str) -> str:
        return runtime.state.next_id(namespace)

    def photo_writes(property_id: str, room_type_id: str | None, photos: Any) -> None:
        """``content.photos`` of a property or room type: create, update or ``is_removed``."""
        if not isinstance(photos, list):
            return
        for sent in photos:
            if not isinstance(sent, dict):
                continue
            existing = store("photos").get(str(sent.get("id") or ""))
            if existing and sent.get("is_removed"):
                store("photos").pop(existing["id"])
            elif existing:
                model.apply_photo(existing, sent)
            elif sent.get("url"):
                position = len(photos_of(property_id, room_type_id))
                photo_id = new_id("chx-photo")
                store("photos")[photo_id] = model.new_photo(
                    photo_id,
                    {**sent, "property_id": property_id, "room_type_id": room_type_id},
                    position,
                )

    # -- Properties ------------------------------------------------------------------------------

    def create_property(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, ("title",)):
            return None, validation_error(details), 422
        property_id = sent.get("id") or new_id("chx-property")
        created = model.new_property(property_id)
        model.apply_property(created, sent)
        if sent.get("group_id") in store("groups"):
            store("group_properties").setdefault(sent["group_id"], []).append(property_id)
        store("properties")[property_id] = created
        photo_writes(property_id, None, (sent.get("content") or {}).get("photos"))
        return created, None, 201

    def update_property(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        if "title" in sent and model.blank(sent["title"]):
            return validation_error({"title": ["can't be blank"]}), 422
        model.apply_property(found, sent)
        photo_writes(found["id"], None, (sent.get("content") or {}).get("photos"))
        return None

    def delete_property(found: dict[str, Any]) -> None:
        property_id = found["id"]
        removed = state().setdefault("removed_with_property", {})
        for collection in PROPERTY_CHILDREN:
            if collection == "photos":
                owned = [
                    p
                    for p in store("photos").values()
                    if p["attributes"]["property_id"] == property_id
                ]
            else:
                owned = children(collection, property_id)
            for child in owned:
                store(collection).pop(child["id"], None)
                removed[child["id"]] = collection
        for members in store("group_properties").values():
            if property_id in members:
                members.remove(property_id)
        for installation_id, installation in list(store("app_installations").items()):
            if installation["property_id"] == property_id:
                store("app_installations").pop(installation_id)
        for channel_id, channel in list(store("channels").items()):
            if property_id in channel["attributes"]["properties"]:
                store("channels").pop(channel_id)
        return None

    collection_routes(
        "properties",
        "property",
        "property",
        create=create_property,
        update=update_property,
        delete=delete_property,
    )

    @router.get("/properties/options", name="list_property_options", include_in_schema=True)
    async def property_options(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                data = [
                    {
                        "attributes": {
                            "id": p["id"],
                            "title": p["attributes"]["title"],
                            "is_owner": True,
                            "currency": p["attributes"]["currency"],
                            "min_stay_type": p["attributes"]["min_stay_type"],
                            "property_type_group": p["attributes"]["property_category"],
                            "group_ids": groups_of(p["id"]),
                        },
                        "id": p["id"],
                        "type": "property",
                    }
                    for p in store("properties").values()
                ]
            return {"data": data}, 200, None

        return await execute(request, "list_property_options", action)

    # Options routes must win over ``/{collection}/{id}``: move them before the item routes.
    def promote(path: str) -> None:
        routes = router.routes
        index = next(i for i, r in enumerate(routes) if getattr(r, "path", "") == path)
        routes.insert(0, routes.pop(index))

    promote("/channex/api/v1/properties/options")

    # -- Groups -----------------------------------------------------------------------------------

    def create_group(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, ("title",)):
            return None, validation_error(details), 422
        group = model.new_group(sent.get("id") or new_id("chx-group"))
        group["attributes"]["title"] = sent["title"]
        return group, None, 201

    def update_group(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        if "title" in sent:
            found["attributes"]["title"] = sent["title"]
        return None

    def delete_group(found: dict[str, Any]) -> None:
        store("group_properties").pop(found["id"], None)
        return None

    collection_routes(
        "groups", "group", "group", create=create_group, update=update_group, delete=delete_group
    )

    @router.post("/groups/{group_id}/properties/{property_id}")
    async def add_property_to_group(group_id: str, property_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                if group_id not in store("groups") or property_id not in store("properties"):
                    return not_found(), 404, None
                members = store("group_properties").setdefault(group_id, [])
                if property_id in members:
                    message = "Only one GroupProperty entity per Group and Property pair allowed!"
                    return validation_error({"property_id": [message]}), 422, None
                members.append(property_id)
            return success(), 200, None

        return await execute(request, "add_property_to_group", action)

    @router.delete("/groups/{group_id}/properties/{property_id}")
    async def remove_property_from_group(
        group_id: str, property_id: str, request: Request
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                members = store("group_properties").get(group_id, [])
                if group_id not in store("groups") or property_id not in store("properties"):
                    return not_found(), 404, None
                if len(groups_of(property_id)) <= 1:
                    # Checked before membership (staging, 2026-12-23).
                    return bad_request("Property must have at least one group"), 400, None
                if property_id not in members:
                    return not_found(), 404, None
                members.remove(property_id)
            return success(), 200, None

        return await execute(request, "remove_property_from_group", action)

    # -- Room types -------------------------------------------------------------------------------

    def create_room_type(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, model.ROOM_TYPE_REQUIRED):
            return None, validation_error(details), 422
        room = model.new_room_type(sent.get("id") or new_id("chx-room"))
        model.apply_room_type(room, sent)
        store("room_types")[room["id"]] = room
        photo_writes(sent.get("property_id"), room["id"], (sent.get("content") or {}).get("photos"))
        return room, None, 201

    def update_room_type(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        blanks = {
            name: ["can't be blank"]
            for name in model.ROOM_TYPE_REQUIRED
            if name in sent and model.blank(sent[name])
        }
        if blanks:
            return validation_error(blanks), 422
        model.apply_room_type(found, sent)
        photo_writes(
            found["links"].get("property"), found["id"], (sent.get("content") or {}).get("photos")
        )
        return None

    def delete_room_type(found: dict[str, Any]) -> None:
        # Channex removes the room's rate plans with it (measured on staging).
        for plan in [
            r for r in store("rate_plans").values() if r["links"].get("room_type") == found["id"]
        ]:
            forget_rate_plan(plan["id"])
            store("rate_plans").pop(plan["id"])
        for photo_id in [
            p for p, v in store("photos").items() if v["attributes"]["room_type_id"] == found["id"]
        ]:
            store("photos").pop(photo_id)
        return None

    collection_routes(
        "room_types",
        "room_type",
        "room_type",
        create=create_room_type,
        update=update_room_type,
        delete=delete_room_type,
    )

    @router.get("/room_types/options")
    async def room_type_options(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            property_id = request.query_params.get("filter[property_id]")
            async with runtime.state.lock:
                data = [
                    {
                        "attributes": {
                            "id": r["id"],
                            "position": r["attributes"]["position"],
                            "title": r["attributes"]["title"],
                            "property_id": property_of(r),
                            "photo": None,
                            "occ_adults": r["attributes"]["occ_adults"],
                            "occ_children": r["attributes"]["occ_children"],
                            "occ_infants": r["attributes"]["occ_infants"],
                            "default_occupancy": r["attributes"]["default_occupancy"],
                        },
                        "id": r["id"],
                        "type": "room_type",
                    }
                    for r in store("room_types").values()
                    if not property_id or property_of(r) == property_id
                ]
            return {"data": data}, 200, None

        return await execute(request, "list_room_type_options", action)

    promote("/channex/api/v1/room_types/options")

    # -- Rate plans -------------------------------------------------------------------------------

    def forget_rate_plan(rate_plan_id: str) -> None:
        for collection in ("tax_sets", "cancellation_policies"):
            for item in store(collection).values():
                ids = item["attributes"].get("associated_rate_plan_ids") or []
                if rate_plan_id in ids:
                    ids.remove(rate_plan_id)

    def create_rate_plan(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, ("room_type_id",)):
            return None, validation_error(details), 422
        plan = model.new_rate_plan(sent.get("id") or new_id("chx-rate"))
        if not sent.get("property_id"):
            room = store("room_types").get(sent["room_type_id"])
            sent = {**sent, "property_id": room and property_of(room)}
        model.apply_rate_plan(plan, sent, lambda: new_id("chx-rate-option"))
        owner = store("properties").get(plan["links"].get("property") or "")
        if owner is not None and not plan["attributes"]["currency"]:
            plan["attributes"]["currency"] = owner["attributes"]["currency"]
        if owner is not None:
            # A new rate plan takes the property's default tax set and cancellation policy.
            defaults = (
                ("tax_set_id", "default_tax_set_id", "tax_sets"),
                (
                    "cancellation_policy_id",
                    "default_cancellation_policy_id",
                    "cancellation_policies",
                ),
            )
            for key, default, collection in defaults:
                chosen = plan["attributes"][key] or owner["attributes"][default]
                plan["attributes"][key] = chosen
                if chosen in store(collection):
                    store(collection)[chosen]["attributes"]["associated_rate_plan_ids"].append(
                        plan["id"]
                    )
        return plan, None, 201

    def settle_rate_plan(plan: dict[str, Any]) -> None:
        # Staging answers ``meal_type: null`` on creation and ``"none"`` on every later read.
        if plan["attributes"]["meal_type"] is None:
            plan["attributes"]["meal_type"] = "none"

    def update_rate_plan(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        model.apply_rate_plan(found, sent, lambda: new_id("chx-rate-option"))
        return None

    def delete_rate_plan(found: dict[str, Any]) -> None:
        forget_rate_plan(found["id"])
        return None

    collection_routes(
        "rate_plans",
        "rate_plan",
        "rate_plan",
        create=create_rate_plan,
        update=update_rate_plan,
        delete=delete_rate_plan,
        after_create=settle_rate_plan,
    )

    @router.get("/rate_plans/options")
    async def rate_plan_options(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            property_id = request.query_params.get("filter[property_id]")
            async with runtime.state.lock:
                data = []
                for plan in store("rate_plans").values():
                    if property_id and property_of(plan) != property_id:
                        continue
                    attributes = plan["attributes"]
                    options = attributes["options"]
                    primary = next((o for o in options if o["is_primary"]), None)
                    data.append(
                        {
                            "attributes": {
                                "id": plan["id"],
                                "title": attributes["title"],
                                "currency": attributes["currency"],
                                "property_id": property_of(plan),
                                "occupancy": primary["occupancy"] if primary else None,
                                "room_type_id": plan["links"].get("room_type"),
                                "parent_rate_plan_id": None,
                                "meal_type": attributes["meal_type"] or "none",
                                "sell_mode": attributes["sell_mode"],
                                "ui_read_only": attributes["ui_read_only"],
                                "rate_category_id": None,
                            },
                            "id": plan["id"],
                            "type": "rate_plan",
                        }
                    )
            return {"data": data}, 200, None

        return await execute(request, "list_rate_plan_options", action)

    promote("/channex/api/v1/rate_plans/options")

    # -- Taxes and tax sets --------------------------------------------------------------------

    def create_tax(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.tax_errors(sent):
            return None, validation_error(details), 422
        tax = model.new_tax(sent.get("id") or new_id("chx-tax"))
        model.apply_tax(tax, sent)
        return tax, None, 201

    def update_tax(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        model.apply_tax(found, sent)
        return None

    def delete_tax(found: dict[str, Any]) -> tuple[Any, int] | None:
        if any(found["id"] in s["links"].get("taxes", []) for s in store("tax_sets").values()):
            message = "can't be remove because used at TaxSet"
            return validation_error({"tax_set_tax_relations": [message]}), 422
        return None

    collection_routes(
        "taxes", "tax", "tax", create=create_tax, update=update_tax, delete=delete_tax
    )

    def create_tax_set(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, ("taxes", "title", "currency")):
            return None, validation_error(details), 422
        tax_set = model.new_tax_set(sent.get("id") or new_id("chx-tax-set"))
        model.apply_tax_set(tax_set, sent)
        for plan_id in tax_set["attributes"]["associated_rate_plan_ids"]:
            if plan_id in store("rate_plans"):
                store("rate_plans")[plan_id]["attributes"]["tax_set_id"] = tax_set["id"]
        owner = store("properties").get(tax_set["links"].get("property") or "")
        if owner is not None and not owner["attributes"]["default_tax_set_id"]:
            owner["attributes"]["default_tax_set_id"] = tax_set["id"]
        return tax_set, None, 201

    def update_tax_set(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        model.apply_tax_set(found, sent)
        return None

    def delete_tax_set(found: dict[str, Any]) -> tuple[Any, int] | None:
        owner = store("properties").get(found["links"].get("property") or "")
        if owner is not None and owner["attributes"]["default_tax_set_id"] == found["id"]:
            message = "Can't remove Tax Set used as default at Property"
            return bad_request({"property_id": [message]}), 422
        for plan in store("rate_plans").values():
            if plan["attributes"]["tax_set_id"] == found["id"]:
                plan["attributes"]["tax_set_id"] = None
        return None

    collection_routes(
        "tax_sets",
        "tax_set",
        "tax_set",
        create=create_tax_set,
        update=update_tax_set,
        delete=delete_tax_set,
    )

    # -- Policies --------------------------------------------------------------------------------

    def create_hotel_policy(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, model.HOTEL_POLICY_REQUIRED):
            return None, validation_error(details), 422
        policy = model.new_hotel_policy(sent.get("id") or new_id("chx-hotel-policy"))
        model.apply_hotel_policy(policy, sent)
        return policy, None, 201

    def update_hotel_policy(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        model.apply_hotel_policy(found, sent)
        return None

    collection_routes(
        "hotel_policies",
        "hotel_policy",
        "hotel_policy",
        create=create_hotel_policy,
        update=update_hotel_policy,
    )

    def create_cancellation_policy(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.missing(sent, model.CANCELLATION_REQUIRED):
            return None, validation_error(details), 422
        policy = model.new_cancellation_policy(sent.get("id") or new_id("chx-cancel-policy"))
        model.apply_cancellation_policy(policy, sent)
        owner = store("properties").get(policy["links"].get("property") or "")
        if owner is not None and not owner["attributes"]["default_cancellation_policy_id"]:
            # The first policy becomes the property default and applies to its rate plans.
            owner["attributes"]["default_cancellation_policy_id"] = policy["id"]
            for plan in children("rate_plans", owner["id"]):
                if not plan["attributes"]["cancellation_policy_id"]:
                    plan["attributes"]["cancellation_policy_id"] = policy["id"]
                    policy["attributes"]["associated_rate_plan_ids"].append(plan["id"])
        return policy, None, 201

    def update_cancellation_policy(
        found: dict[str, Any], sent: dict[str, Any]
    ) -> tuple[Any, int] | None:
        model.apply_cancellation_policy(found, sent)
        return None

    def delete_cancellation_policy(found: dict[str, Any]) -> None:
        owner = store("properties").get(found["links"].get("property") or "")
        if (
            owner is not None
            and owner["attributes"]["default_cancellation_policy_id"] == found["id"]
        ):
            owner["attributes"]["default_cancellation_policy_id"] = None
        for plan in store("rate_plans").values():
            if plan["attributes"]["cancellation_policy_id"] == found["id"]:
                plan["attributes"]["cancellation_policy_id"] = None
        return None

    collection_routes(
        "cancellation_policies",
        "cancellation_policy",
        "cancellation_policy",
        create=create_cancellation_policy,
        update=update_cancellation_policy,
        delete=delete_cancellation_policy,
    )

    # -- Photos ----------------------------------------------------------------------------------

    def create_photo(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if model.blank(sent.get("url")):
            return None, bad_request({"photo": ["url is missing"]}), 422
        position = len(photos_of(sent.get("property_id"), sent.get("room_type_id")))
        return model.new_photo(sent.get("id") or new_id("chx-photo"), sent, position), None, 201

    def update_photo(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        model.apply_photo(found, sent)
        return None

    def photo_filter(resource: dict[str, Any], request: Request) -> bool:
        room = request.query_params.get("filter[room_type_id]")
        return not room or resource["attributes"]["room_type_id"] == room

    collection_routes(
        "photos",
        "photo",
        "photo",
        create=create_photo,
        update=update_photo,
        list_filter=photo_filter,
    )

    # -- Webhooks --------------------------------------------------------------------------------

    def create_webhook(sent: dict[str, Any]) -> tuple[dict[str, Any] | None, Any, int]:
        if details := model.webhook_errors(sent, creating=True):
            return None, validation_error(details), 422
        webhook = model.new_webhook(sent.get("id") or new_id("chx-webhook"))
        model.apply_webhook(webhook, sent)
        return webhook, None, 201

    def update_webhook(found: dict[str, Any], sent: dict[str, Any]) -> tuple[Any, int] | None:
        if details := model.webhook_errors(sent, creating=False):
            return validation_error(details), 422
        model.apply_webhook(found, sent)
        return None

    collection_routes(
        "webhooks", "webhook", "webhook", create=create_webhook, update=update_webhook
    )

    # -- Facilities --------------------------------------------------------------------------------

    def facility_routes(path: str, key: str) -> None:
        def items() -> list[dict[str, Any]]:
            return [
                {"attributes": dict(f), "id": f["id"], "type": "facility"}
                for f in model.snapshot("facilities")["data"][key]
            ]

        @router.get(f"/{path}", name=f"list_{path}")
        async def list_facilities(request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                async with runtime.state.lock:
                    extra = list(state().get(path, {}).values())
                body, status = page(request, items() + copy.deepcopy(extra))
                return body, status, None

            return await execute(request, f"list_{path}", action)

        @router.get(f"/{path}/options", name=f"list_{path}_options")
        async def facility_options(request: Request) -> Response:
            async def action() -> tuple[Any, int, Any]:
                return {"data": items()}, 200, None

            return await execute(request, f"list_{path}_options", action)

    facility_routes("property_facilities", "property_facilities")
    facility_routes("room_facilities", "room_facilities")

    # -- ARI ---------------------------------------------------------------------------------------

    def days(value: dict[str, Any]) -> list[str] | None:
        if value.get("date"):
            start = end = value["date"]
        elif value.get("date_from") and value.get("date_to"):
            start, end = value["date_from"], value["date_to"]
        else:
            return None
        try:
            first, last = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            return None
        return [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]

    def ari_warning(value: dict[str, Any], resource_key: str) -> dict[str, list[str]]:
        warning: dict[str, list[str]] = {}
        if days(value) is None:
            warning["date"] = ["Should be included field date or fields pair date_from-date_to"]
        if not value.get(resource_key):
            warning[resource_key] = ["can't be blank"]
        for key in NON_NEGATIVE:
            if isinstance(value.get(key), int) and value[key] < 0:
                warning[key] = ["must be greater than or equal to 0"]
        for key in AT_LEAST_ONE:
            if isinstance(value.get(key), int) and value[key] < 1:
                warning[key] = ["must be greater than or equal to 1"]
        return warning

    async def push(
        request: Request, operation: str, collection: str, resource_key: str
    ) -> Response:
        """ARI updates are queued: one ``task`` per accepted request; refused values come back
        as ``meta.warnings`` with a 200 (measured on staging)."""

        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            values = payload.get("values", []) if isinstance(payload, dict) else []
            warnings, accepted = [], []
            for value in values if isinstance(values, list) else []:
                if not isinstance(value, dict):
                    continue
                if warning := ari_warning(value, resource_key):
                    warnings.append({"warning": warning, **value})
                else:
                    accepted.append(value)
            async with runtime.state.lock:
                grid = state().setdefault(f"{collection}_grid", {})
                for value in accepted:
                    target = grid.setdefault(value[resource_key], {})
                    for day in days(value) or []:
                        cell = target.setdefault(day, {})
                        for key, item in value.items():
                            if key in {"date", "date_from", "date_to", "property_id", resource_key}:
                                continue
                            cell[key] = model.minor_to_decimal(item) if key == "rate" else item
                    state().setdefault(collection, []).append(value)
                data = [{"id": new_id("chx-task"), "type": "task"}] if accepted else []
            meta: dict[str, Any] = {"message": "Success"}
            if warnings:
                meta["warnings"] = warnings
            return {"data": data, "meta": meta}, 200, payload

        return await execute(request, operation, action)

    @router.post("/availability")
    async def push_availability(request: Request) -> Response:
        return await push(request, "push_availability", "availability", "room_type_id")

    @router.post("/restrictions")
    async def push_restrictions(request: Request) -> Response:
        return await push(request, "push_restrictions", "restrictions", "rate_plan_id")

    def date_range(request: Request) -> list[str] | None:
        query = request.query_params
        exact = query.get("filter[date]")
        low = query.get("filter[date][gte]") or query.get("filter[date][gt]") or exact
        high = query.get("filter[date][lte]") or query.get("filter[date][lt]") or exact
        if not low or not high:
            return None
        return days({"date_from": low, "date_to": high})

    def availability_on(room_type_id: str | None, day: str) -> int:
        cell = state().get("availability_grid", {}).get(room_type_id or "", {}).get(day, {})
        return cell.get("availability", 0)

    @router.get("/availability")
    async def get_availability(request: Request) -> Response:
        """``{"data": {room_type_id: {date: availability}}}`` for every room of the property."""

        async def action() -> tuple[Any, int, Any]:
            requested = date_range(request)
            if requested is None:
                return bad_request(["date is required"]), 400, None
            property_id = request.query_params.get("filter[property_id]")
            async with runtime.state.lock:
                rooms = [
                    r["id"]
                    for r in store("room_types").values()
                    if not property_id or property_of(r) == property_id
                ]
                grid = {
                    room: {day: availability_on(room, day) for day in requested} for room in rooms
                }
            return {"data": grid}, 200, None

        return await execute(request, "get_availability", action)

    @router.get("/restrictions")
    async def get_restrictions(request: Request) -> Response:
        """``{"data": {rate_plan_id: {date: {restriction: value, unavailable_reasons}}}}``."""

        async def action() -> tuple[Any, int, Any]:
            requested = date_range(request)
            if requested is None:
                return bad_request(["date is required"]), 400, None
            names = request.query_params.get("filter[restrictions]")
            if not names:
                return bad_request(["restrictions is required"]), 400, None
            wanted = {n.strip() for n in names.split(",")}
            fields = [f for f in RESTRICTION_FIELDS if f in wanted]
            property_id = request.query_params.get("filter[property_id]")
            async with runtime.state.lock:
                grid: dict[str, Any] = {}
                for plan in store("rate_plans").values():
                    if property_id and property_of(plan) != property_id:
                        continue
                    pushed = state().get("restrictions_grid", {}).get(plan["id"], {})
                    grid[plan["id"]] = {
                        day: restriction_cell(plan, pushed.get(day, {}), day, fields)
                        for day in requested
                    }
            return {"data": grid}, 200, None

        return await execute(request, "get_restrictions", action)

    def restriction_cell(
        plan: dict[str, Any], pushed: dict[str, Any], day: str, fields: list[str]
    ) -> dict[str, Any]:
        weekday = date.fromisoformat(day).weekday()
        attributes = plan["attributes"]
        base = {
            "min_stay_through": attributes["min_stay_through"][weekday],
            "availability": availability_on(plan["links"].get("room_type"), day),
            "closed_to_arrival": attributes["closed_to_arrival"][weekday],
            "closed_to_departure": attributes["closed_to_departure"][weekday],
            "max_stay": attributes["max_stay"][weekday],
            "min_stay_arrival": attributes["min_stay_arrival"][weekday],
            "rate": model.primary_rate(plan),
            "stop_sell": attributes["stop_sell"][weekday],
            "availability_offset": 0,
            "max_availability": None,
        }
        if "min_stay" in pushed:  # ``min_stay`` writes the property's min stay type
            base["min_stay_arrival"] = base["min_stay_through"] = pushed["min_stay"]
        base.update({k: v for k, v in pushed.items() if k in base})
        cell = {name: base[name] for name in fields}
        cell["unavailable_reasons"] = []
        return cell

    # -- Applications --------------------------------------------------------------------------

    def installation_view(installation: dict[str, Any], *, listed: bool) -> dict[str, Any]:
        if listed:  # the installed list nests ``relationships`` inside the attributes
            attributes = {
                "id": installation["id"],
                "settings": copy.deepcopy(installation["settings"]),
                "property_id": installation["property_id"],
                "relationships": {"rate_plans": {"data": []}},
                "application_id": installation["application_id"],
                "application_code": installation["application_code"],
            }
            return {
                "attributes": attributes,
                "id": installation["id"],
                "type": "application_installation",
            }
        attributes = {
            "id": installation["id"],
            "settings": copy.deepcopy(installation["settings"]),
            "inserted_at": installation["inserted_at"],
            "property_id": installation["property_id"],
            "is_active": installation["is_active"],
            "application_id": installation["application_id"],
            "application_code": installation["application_code"],
        }
        return {
            "attributes": attributes,
            "id": installation["id"],
            "type": "application_installation",
            "relationships": {"rate_plans": {"data": []}},
        }

    @router.get("/applications")
    async def list_applications(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return {"data": model.applications()}, 200, None

        return await execute(request, "list_applications", action)

    @router.get("/applications/installed")
    async def list_installed_applications(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                data = [
                    installation_view(i, listed=True) for i in store("app_installations").values()
                ]
            return {"data": data}, 200, None

        return await execute(request, "list_installed_applications", action)

    @router.post("/applications/install")
    async def install_application(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            sent = payload.get("application_installation") if isinstance(payload, dict) else None
            sent = sent if isinstance(sent, dict) else {}
            catalogue = {a["attributes"]["code"]: a for a in model.applications()}
            by_id = {a["id"]: a for a in catalogue.values()}
            application = catalogue.get(sent.get("application_code")) or by_id.get(
                sent.get("application_id")
            )
            async with runtime.state.lock:
                if application is None or sent.get("property_id") not in store("properties"):
                    return not_found(), 404, payload
                code = application["attributes"]["code"]
                if any(
                    i["property_id"] == sent["property_id"] and i["application_code"] == code
                    for i in store("app_installations").values()
                ):
                    message = "Only one Application Installation entity per Property allowed!"
                    return validation_error({"application_id": [message]}), 422, payload
                installation_id = new_id("chx-app-installation")
                installation = {
                    "id": installation_id,
                    "settings": {},
                    "inserted_at": timestamp(),
                    "property_id": sent["property_id"],
                    "is_active": True,
                    "application_id": application["id"],
                    "application_code": code,
                }
                store("app_installations")[installation_id] = installation
            return {"data": installation_view(installation, listed=False)}, 200, payload

        return await execute(request, "install_application", action)

    @router.delete("/applications/{installation_id}/uninstall")
    async def uninstall_application(installation_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                if store("app_installations").pop(installation_id, None) is None:
                    return not_found(), 404, None
            return success(), 200, None

        return await execute(request, "uninstall_application", action)

    # -- Messages ----------------------------------------------------------------------------

    def messaging_enabled() -> bool:
        """Staging answers 403 ``forbidden`` to the message endpoints while no property of the
        account has the Messages application (STA-51); with one installed they answer."""
        return any(
            i["application_code"] == model.MESSAGES_APPLICATION
            for i in store("app_installations").values()
        )

    def thread_view(thread: dict[str, Any]) -> dict[str, Any]:
        attributes = {
            k: v for k, v in (thread.get("attributes") or {}).items() if k not in {"messages"}
        }
        messages = thread.get("messages") or []
        attributes.setdefault("title", None)
        attributes.setdefault("is_closed", False)
        attributes.setdefault("provider", None)
        attributes["message_count"] = len(messages)
        last = messages[-1]["attributes"] if messages else None
        attributes["last_message"] = (
            {k: last.get(k) for k in ("attachments", "inserted_at", "message", "sender")}
            if last
            else None
        )
        attributes["last_message_received_at"] = last["inserted_at"] if last else None
        attributes.setdefault("inserted_at", None)
        attributes.setdefault("updated_at", attributes["inserted_at"])
        links = thread.get("links") or {}
        relationships = {
            kind: link(kind, links.get(kind))
            for kind in ("booking", "channel", "property")
            if links.get(kind) or kind == "property"
        }
        if not links.get("property") and property_of(thread):
            relationships["property"] = link("property", property_of(thread))
        return {
            "attributes": copy.deepcopy(attributes),
            "id": thread["id"],
            "relationships": relationships,
            "type": "message_thread",
        }

    def message_view(message: dict[str, Any], thread_id: str) -> dict[str, Any]:
        relationships: dict[str, Any] = {"message_thread": link("message_thread", thread_id)}
        if message["attributes"].get("sender") == "property":
            relationships["user"] = link("user", LAB_USER["id"])
        return {
            "attributes": copy.deepcopy(message["attributes"]),
            "id": message["id"],
            "relationships": relationships,
            "type": "message",
        }

    async def messaging(request: Request, operation: str, action: Action) -> Response:
        async def gated() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                enabled = messaging_enabled()
            if not enabled:
                return forbidden(), 403, None
            return await action()

        return await execute(request, operation, gated)

    @router.get("/message_threads")
    async def list_message_threads(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            property_id = request.query_params.get("filter[property_id]")
            async with runtime.state.lock:
                threads = [
                    thread_view(t)
                    for t in store("message_threads").values()
                    if not property_id or property_of(t) == property_id
                ]
            threads.sort(
                key=lambda t: t["attributes"]["last_message_received_at"] or "", reverse=True
            )
            body, status = page(request, threads, LIST_ORDER["message_threads"], presorted=True)
            return body, status, None

        return await messaging(request, "list_message_threads", action)

    def thread_or_404(thread_id: str) -> dict[str, Any] | None:
        return store("message_threads").get(thread_id)

    @router.get("/message_threads/{thread_id}")
    async def get_message_thread(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = thread_or_404(thread_id)
                if thread is None:
                    return not_found(), 404, None
                return {"data": thread_view(thread)}, 200, None

        return await messaging(request, "get_message_thread", action)

    @router.get("/message_threads/{thread_id}/messages")
    async def list_thread_messages(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = thread_or_404(thread_id)
                if thread is None:
                    return not_found(), 404, None
                messages = [message_view(m, thread_id) for m in thread.get("messages") or []]
            messages.reverse()  # newest first
            body, status = page(request, messages, ("inserted_at", "desc"), presorted=True)
            return body, status, None

        return await messaging(request, "list_thread_messages", action)

    @router.post("/message_threads/{thread_id}/messages")
    async def send_message(thread_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            sent = payload.get("message") if isinstance(payload, dict) else None
            text = sent.get("message") if isinstance(sent, dict) else None
            async with runtime.state.lock:
                thread = thread_or_404(thread_id)
                if thread is None:
                    return not_found(), 404, payload
                if model.blank(text):
                    return validation_error({"message": ["can't be blank"]}), 422, payload
                message = add_message(thread, text, "property", sent.get("attachments") or [])
                return {"data": message_view(message, thread_id)}, 200, payload

        return await messaging(request, "send_message", action)

    def add_message(
        thread: dict[str, Any], text: str, sender: str, attachments: list[Any]
    ) -> dict[str, Any]:
        now = timestamp()
        message = {
            "id": new_id("chx-message"),
            "type": "message",
            "attributes": {
                "attachments": list(attachments),
                "inserted_at": now,
                "message": text,
                "sender": sender,
                "updated_at": now,
            },
        }
        thread.setdefault("messages", []).append(message)
        thread.setdefault("attributes", {})["updated_at"] = now
        return message

    async def mutate_thread(request: Request, thread_id: str, operation: str, key: str) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                thread = thread_or_404(thread_id)
                if thread is None:
                    return not_found(), 404, None
                thread.setdefault("attributes", {})[key] = True
                return {"data": thread_view(thread)}, 200, None

        return await messaging(request, operation, action)

    @router.post("/message_threads/{thread_id}/close")
    async def close_thread(thread_id: str, request: Request) -> Response:
        return await mutate_thread(request, thread_id, "close_thread", "is_closed")

    @router.post("/message_threads/{thread_id}/no_reply_needed")
    async def mark_no_reply(thread_id: str, request: Request) -> Response:
        return await mutate_thread(request, thread_id, "mark_no_reply", "no_reply_needed")

    # -- One-time token, booking revisions ----------------------------------------------------

    @router.post("/auth/one_time_token")
    async def create_one_time_token(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            async with runtime.state.lock:
                token = new_id("chx-token")
            body = {"data": {"token": token}, "meta": {"message": ONE_TIME_TOKEN_MESSAGE}}
            return body, 200, payload

        return await execute(request, "create_one_time_token", action)

    @router.get("/booking_revisions/feed")
    async def booking_revision_feed(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            property_id = request.query_params.get("filter[property_id]")
            async with runtime.state.lock:
                revisions = [
                    copy.deepcopy(value)
                    for value in store("booking_revisions").values()
                    if not value.get("acked")
                    and (not property_id or property_of(value) == property_id)
                ]
            body, status = page(request, revisions, ("inserted_at", "asc"), presorted=True)
            return body, status, None

        return await execute(request, "booking_revision_feed", action)

    @router.post("/booking_revisions/{revision_id}/ack")
    async def ack_booking_revision(revision_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                revision = store("booking_revisions").get(revision_id)
                if revision is None:
                    return not_found(), 404, None
                revision["acked"] = True
            return {"data": revision}, 200, None

        return await execute(request, "ack_booking_revision", action)

    @router.get("/booking_revisions/{revision_id}")
    async def get_booking_revision(revision_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                found = store("booking_revisions").get(revision_id)
            if found is None:
                return not_found(), 404, None
            return {"data": found}, 200, None

        return await execute(request, "get_booking_revision", action)

    register_channel_routes(router, runtime, execute)

    outer = APIRouter()
    outer.include_router(router)
    register_airbnb_consent_page(outer, runtime)
    register_guest_message_page(outer, runtime, add_message)
    return outer


def register_guest_message_page(router: APIRouter, runtime: Runtime, add_message: Any) -> None:
    """Lab stand-in for a guest writing through an OTA (threads exist only from OTAs).

    ``POST /channex/lab/guest_messages`` with ``{"property_id", "message", "title"?,
    "provider"?, "booking_id"?, "channel_id"?, "thread_id"?}`` adds a guest message, creating
    the thread when needed, and answers the thread id.
    """

    @router.post("/channex/lab/guest_messages", tags=["Channex"])
    async def guest_message(request: Request) -> Response:
        payload = await json_body(request)
        if not isinstance(payload, dict) or model.blank(payload.get("message")):
            return JSONResponse(validation_error({"message": ["can't be blank"]}), status_code=422)
        async with runtime.state.lock:
            threads = runtime.state.resources["channex"].setdefault("message_threads", {})
            thread_id = payload.get("thread_id") or runtime.state.next_id("chx-thread")
            thread = threads.get(thread_id)
            if thread is None:
                now = (
                    runtime.state.clock.now()
                    .replace(tzinfo=None)
                    .isoformat(timespec="microseconds")
                )
                thread = {
                    "id": thread_id,
                    "type": "message_thread",
                    "attributes": {
                        "title": payload.get("title") or "Synthetic guest",
                        "is_closed": False,
                        "provider": payload.get("provider") or "BookingCom",
                        "inserted_at": now,
                        "updated_at": now,
                    },
                    "links": {
                        "property": payload.get("property_id"),
                        "booking": payload.get("booking_id"),
                        "channel": payload.get("channel_id"),
                    },
                    "messages": [],
                }
                threads[thread_id] = thread
            thread["attributes"]["is_closed"] = False
            add_message(thread, payload["message"], "guest", [])
        return JSONResponse({"data": {"thread_id": thread_id}}, status_code=201)
