"""Channex channel connections: Hotel ID channels, the Airbnb authorization link and Vrbo.

Shapes follow the official Channex OpenAPI stored in
``contracts/reference/channex/openapi/`` (``Channex.io — Channels``); the Lab's responses are
validated against it by ``tests/test_channex_official_schema.py``. Behaviour that the
specification leaves open (which synthetic hotel is "ready", what a refused mapping says) is
modelled from the official guides and is marked ``implemented`` (not ``verified``) in
``contracts/reference/channex/consumed-surface.yaml``.
"""

import copy
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from provider_lab.providers.channex.scenarios import (
    AIRBNB_ADAPTER,
    AIRBNB_LINK_VALIDITY_SECONDS,
    HOTEL_ID_ADAPTERS,
    KNOWN_ADAPTERS,
    airbnb_listings,
)
from provider_lab.runtime import Runtime

Action = Callable[[], Awaitable[tuple[Any, int, Any]]]
Execute = Callable[[Request, str, Action], Awaitable[Response]]


def not_found() -> dict[str, Any]:
    return {"errors": {"code": "resource_not_found", "title": "Resource Not Found"}}


def bad_request() -> dict[str, Any]:
    return {"errors": {"code": "bad_request", "title": "Bad Request"}}


def invalid_arguments(details: dict[str, list[str]]) -> dict[str, Any]:
    """``Common.Errors.InvalidArguments``: malformed request arguments."""
    return {"errors": {"code": "bad_request", "title": "Bad Request", "details": details}}


def validation_error(details: dict[str, list[str]]) -> dict[str, Any]:
    """``Common.Errors.ValidationError``: a well-formed request the resource rules refuse."""
    return {"errors": {"code": "validation_error", "title": "Validation Error", "details": details}}


def success_message() -> dict[str, Any]:
    return {"meta": {"message": "Success"}}


def register_channel_routes(router: APIRouter, runtime: Runtime, execute: Execute) -> None:
    def state() -> dict[str, Any]:
        return runtime.state.resources["channex"]

    def timestamp() -> str:
        # Channex timestamps are ISO 8601 without a timezone offset.
        return runtime.state.clock.now().replace(tzinfo=None).isoformat(timespec="microseconds")

    def channel_view(channel: dict[str, Any], *, single: bool = False) -> dict[str, Any]:
        """``Channels.ChannelResource`` (list, create) or ``ChannelReadResource`` (single)."""
        internal = {"group_id", "listings"}
        attributes = {k: v for k, v in channel["attributes"].items() if k not in internal}
        relationships: dict[str, Any] = {
            "group": {"data": {"id": channel["attributes"]["group_id"], "type": "group"}},
            "properties": {
                "data": [
                    {"id": pid, "type": "property"} for pid in channel["attributes"]["properties"]
                ]
            },
        }
        if single:
            relationships["known_mappings"] = {"data": []}
        return {
            "type": "channel",
            "id": channel["id"],
            "attributes": copy.deepcopy(attributes),
            "relationships": relationships,
        }

    def new_channel(
        channel_id: str,
        *,
        adapter: str,
        title: str | None,
        group_id: str,
        properties: list[str],
        settings: dict[str, Any],
        currency: str | None,
        rate_plans: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = timestamp()
        return {
            "id": channel_id,
            "type": "channel",
            "attributes": {
                "id": channel_id,
                "title": title or f"{adapter} channel",
                "channel": adapter,
                "currency": currency,
                # A new connection is always created disabled.
                "is_active": False,
                "status": "pending",
                "settings": settings,
                "rate_plans": [mapping_row(row) for row in rate_plans],
                "properties": list(properties),
                "actions": ["load_future_reservations"] if adapter in HOTEL_ID_ADAPTERS else [],
                "expected_removal_date": None,
                "inserted_at": now,
                "updated_at": now,
                "group_id": group_id,
            },
        }

    def mapping_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": runtime.state.next_id("chx-channel-rate-plan"),
            "rate_plan_id": row.get("rate_plan_id"),
            "settings": dict(row.get("settings") or {}),
        }

    # -- Hotel ID probes: test_connection, mapping_details, connection_details ---------------

    async def probe(request: Request) -> tuple[Any, dict[str, Any] | None, dict[str, Any] | None]:
        """The ``{channel, settings}`` body, the synthetic hotel it names, or the 422 to answer."""
        payload = await request.json()
        adapter = payload.get("channel")
        hotel_id = str((payload.get("settings") or {}).get("hotel_id") or "")
        details: dict[str, list[str]] = {}
        if adapter not in HOTEL_ID_ADAPTERS:
            details["channel"] = ["is invalid"]
        if not hotel_id:
            details["settings.hotel_id"] = ["can't be blank"]
        if details:
            return payload, None, invalid_arguments(details)
        async with runtime.state.lock:
            hotel = copy.deepcopy(state()["ota_hotels"].get(f"{adapter}:{hotel_id}"))
        return payload, hotel, None

    def ready(hotel: dict[str, Any] | None) -> bool:
        return bool(hotel and hotel["ready"])

    @router.post("/channels/test_connection")
    async def test_channel_connection(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload, hotel, error = await probe(request)
            if error:
                return error, 422, payload
            # 200 either way; for Booking.com ``errors`` is null in both cases.
            return {"data": {"success": ready(hotel), "errors": None}}, 200, payload

        return await execute(request, "test_channel_connection", action)

    @router.post("/channels/mapping_details")
    async def channel_mapping_details(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload, hotel, error = await probe(request)
            if error:
                return error, 422, payload
            if not ready(hotel):
                return {"errors": "Hotel is not ready for connection"}, 422, payload
            data = {"pricing_type": hotel["pricing_type"], "rooms": hotel["rooms"]}
            return {"data": data}, 200, payload

        return await execute(request, "channel_mapping_details", action)

    @router.post("/channels/connection_details")
    async def channel_connection_details(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload, hotel, error = await probe(request)
            if error:
                return error, 422, payload
            if not ready(hotel):
                body = bad_request()
                body["errors"]["details"] = "Hotel is not ready for connection"
                return body, 400, payload
            details = {"type": "connection_details", "attributes": {"currency": hotel["currency"]}}
            return {"data": details}, 200, payload

        return await execute(request, "channel_connection_details", action)

    # -- Channel connections -----------------------------------------------------------------

    def creation_errors(channel: dict[str, Any]) -> dict[str, list[str]]:
        """What Channex refuses in a new connection: unknown resources, OTA rates, a taken hotel."""
        resources = state()
        details: dict[str, list[str]] = {}
        adapter = channel.get("channel")
        if adapter not in KNOWN_ADAPTERS:
            details["channel"] = ["is invalid"]
        if channel.get("group_id") not in resources["groups"]:
            details["group_id"] = ["is invalid"]
        properties = channel.get("properties") or []
        if not properties:
            details["properties"] = ["can't be blank"]
        elif any(pid not in resources["properties"] for pid in properties):
            details["properties"] = ["is invalid"]
        elif adapter in HOTEL_ID_ADAPTERS and len(properties) != 1:
            details["properties"] = ["accepts only one property for this channel"]
        hotel = None
        if adapter in HOTEL_ID_ADAPTERS:
            hotel_id = str((channel.get("settings") or {}).get("hotel_id") or "")
            hotel = resources["ota_hotels"].get(f"{adapter}:{hotel_id}")
            if not ready(hotel):
                details["settings.hotel_id"] = ["is invalid"]
            elif any(
                existing["attributes"]["channel"] == adapter
                and existing["attributes"]["settings"].get("hotel_id") == hotel_id
                for existing in resources["channels"].values()
            ):
                details["settings.hotel_id"] = ["has already been taken"]
        for index, mapping in enumerate(channel.get("rate_plans") or []):
            if mapping.get("rate_plan_id") not in resources["rate_plans"]:
                details[f"rate_plans.{index}.rate_plan_id"] = ["is invalid"]
            if ready(hotel) and not writable_rate(hotel, mapping.get("settings") or {}):
                details[f"rate_plans.{index}.settings"] = ["is invalid"]
        return details

    def writable_rate(hotel: dict[str, Any], settings: dict[str, Any]) -> bool:
        room = next(
            (r for r in hotel["rooms"] if str(r["id"]) == str(settings.get("room_type_code"))),
            None,
        )
        rate = next(
            (
                r
                for r in (room or {}).get("rates", [])
                if str(r["id"]) == str(settings.get("rate_plan_code"))
            ),
            None,
        )
        return rate is not None and not rate.get("readonly")

    @router.post("/channels")
    async def create_channel(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            channel = payload.get("channel")
            if not isinstance(channel, dict):
                return invalid_arguments({"channel": ["can't be blank"]}), 422, payload
            async with runtime.state.lock:
                details = creation_errors(channel)
                if details:
                    return validation_error(details), 422, payload
                adapter = channel["channel"]
                settings = dict(channel.get("settings") or {})
                currency = channel.get("currency")
                if adapter in HOTEL_ID_ADAPTERS:
                    hotel = state()["ota_hotels"][f"{adapter}:{settings['hotel_id']}"]
                    currency = hotel["currency"]  # the channel-reported currency wins
                    settings.setdefault("machine_account", "Provider-Lab")
                channel_id = runtime.state.next_id("chx-channel")
                stored = new_channel(
                    channel_id,
                    adapter=adapter,
                    title=channel.get("title"),
                    group_id=channel["group_id"],
                    properties=channel["properties"],
                    settings=settings,
                    currency=currency,
                    rate_plans=list(channel.get("rate_plans") or []),
                )
                state()["channels"][channel_id] = stored
                view = channel_view(stored)
            return {"data": view}, 201, payload

        return await execute(request, "create_channel", action)

    @router.get("/channels")
    async def list_channels(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            property_id = request.query_params.get("filter[property_id]")
            group_id = request.query_params.get("filter[group_id]")
            async with runtime.state.lock:
                channels = [
                    channel_view(c)
                    for c in state()["channels"].values()
                    if (not property_id or property_id in c["attributes"]["properties"])
                    and (not group_id or c["attributes"]["group_id"] == group_id)
                ]
            page = request.query_params.get("pagination[page]", "1")
            limit = request.query_params.get("pagination[limit]", "10")
            if not (
                page.isdigit() and limit.isdigit() and int(page) >= 1 and 1 <= int(limit) <= 100
            ):
                details = {"pagination": ["page must be positive, limit between 1 and 100"]}
                return invalid_arguments(details), 422, None
            page_number, page_size = int(page), int(limit)
            start = (page_number - 1) * page_size
            meta = {
                "page": page_number,
                "limit": page_size,
                "total": len(channels),
                "order_by": "inserted_at",
                "order_direction": "asc",
            }
            return {"data": channels[start : start + page_size], "meta": meta}, 200, None

        return await execute(request, "list_channels", action)

    @router.get("/channels/{channel_id}")
    async def get_channel(channel_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                channel = state()["channels"].get(channel_id)
                view = channel_view(channel, single=True) if channel else None
            if view is None:
                return not_found(), 404, None
            return {"data": view}, 200, None

        return await execute(request, "get_channel", action)

    @router.post("/channels/{channel_id}/activate")
    async def activate_channel(channel_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                channel = state()["channels"].get(channel_id)
                if channel is None:
                    return not_found(), 404, None
                attributes = channel["attributes"]
                if not attributes["rate_plans"]:
                    return validation_error({"rate_plans": ["can't be blank"]}), 422, None
                if not attributes["is_active"]:
                    attributes.update(
                        is_active=True,
                        status="active",
                        expected_removal_date=None,
                        updated_at=timestamp(),
                    )
            return success_message(), 200, None

        return await execute(request, "activate_channel", action)

    # -- Airbnb --------------------------------------------------------------------------------

    @router.get("/channels/{channel_id}/action/listings")
    async def list_airbnb_listings(channel_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                channel = state()["channels"].get(channel_id)
                if channel is None:
                    return not_found(), 404, None
                if channel["attributes"]["channel"] != AIRBNB_ADAPTER:
                    return bad_request(), 400, None
                listings = copy.deepcopy(channel["attributes"].get("listings") or [])
            return {"data": {"listing_id_dictionary": {"values": listings}}}, 200, None

        return await execute(request, "airbnb_listings", action)

    @router.post("/channels/{channel_id}/mappings")
    async def map_airbnb_listing(channel_id: str, request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            mapping = payload.get("mapping")
            if not isinstance(mapping, dict):
                return invalid_arguments({"mapping": ["can't be blank"]}), 422, payload
            listing_id = str((mapping.get("settings") or {}).get("listing_id") or "")
            async with runtime.state.lock:
                channel = state()["channels"].get(channel_id)
                if channel is None:
                    return not_found(), 404, payload
                attributes = channel["attributes"]
                details: dict[str, list[str]] = {}
                if attributes["channel"] != AIRBNB_ADAPTER:
                    details["channel"] = ["is invalid"]
                if mapping.get("rate_plan_id") not in state()["rate_plans"]:
                    details["rate_plan_id"] = ["is invalid"]
                listings = {str(row["id"]) for row in attributes.get("listings") or []}
                if listing_id not in listings:
                    details["settings.listing_id"] = ["is invalid"]
                elif any(
                    str(row["settings"].get("listing_id")) == listing_id
                    for row in attributes["rate_plans"]
                ):
                    details["settings.listing_id"] = ["has already been taken"]
                if details:
                    return validation_error(details), 422, payload
                row = mapping_row(
                    {"rate_plan_id": mapping["rate_plan_id"], "settings": mapping["settings"]}
                )
                attributes["rate_plans"].append(row)
                attributes["updated_at"] = timestamp()
            resource = {
                "type": "channel_rate_plan",
                "id": row["id"],
                "attributes": {"id": row["id"], "settings": dict(row["settings"])},
                "relationships": {"channel": {"data": {"id": channel_id, "type": "channel"}}},
            }
            return {"data": resource}, 200, payload

        return await execute(request, "map_airbnb_listing", action)

    @router.post("/meta/airbnb/connection_link")
    async def airbnb_connection_link(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await request.json()
            link = payload.get("connection_link")
            if not isinstance(link, dict):
                return invalid_arguments({"connection_link": ["can't be blank"]}), 422, payload
            details: dict[str, list[str]] = {}
            async with runtime.state.lock:
                if link.get("group_id") not in state()["groups"]:
                    details["group_id"] = ["is invalid"]
                properties = link.get("properties") or []
                if not properties or any(p not in state()["properties"] for p in properties):
                    details["properties"] = ["is invalid"]
                for key in ("redirect_uri", "failure_redirect_uri"):
                    value = link.get(key)
                    if value is not None and not str(value).startswith(("http://", "https://")):
                        details[key] = ["is invalid"]
                if details:
                    return invalid_arguments(details), 422, payload
                link_id = runtime.state.next_id("chx-airbnb-link")
                expires_at = runtime.state.clock.now() + timedelta(
                    seconds=AIRBNB_LINK_VALIDITY_SECONDS
                )
                state()["connection_links"][link_id] = {
                    "id": link_id,
                    "group_id": link["group_id"],
                    "properties": list(properties),
                    "title": link.get("title"),
                    "settings": dict(link.get("settings") or {}),
                    "token": link.get("token"),
                    "redirect_uri": link.get("redirect_uri"),
                    "failure_redirect_uri": link.get("failure_redirect_uri"),
                    "expires_at": expires_at.isoformat(),
                    "used": False,
                }
            url = str(request.base_url).rstrip("/") + f"/channex/lab/airbnb/authorize/{link_id}"
            return {"data": {"type": "connection_link", "attributes": {"url": url}}}, 200, payload

        return await execute(request, "airbnb_connection_link", action)


def register_airbnb_consent_page(router: APIRouter, runtime: Runtime) -> None:
    """The Lab stand-in for the Airbnb consent screen the owner opens from the link.

    ``decision=allow`` (default) creates the inactive Airbnb connection, as Channex does once the
    owner authorizes, and redirects to ``redirect_uri`` with
    ``?success=true&channel_id={id}&token={token}``. ``decision=deny``, a used link or a link
    older than two hours of Lab clock time redirect to ``failure_redirect_uri?success=false``.
    Without a redirect URI the outcome is answered as JSON.
    """

    @router.get("/channex/lab/airbnb/authorize/{link_id}", tags=["Channex"])
    async def authorize(link_id: str, decision: str = "allow") -> Response:
        async with runtime.state.lock:
            resources = runtime.state.resources["channex"]
            link = resources["connection_links"].get(link_id)
            if link is None:
                return JSONResponse(not_found(), status_code=404)
            expired = runtime.state.clock.now().isoformat() > link["expires_at"]
            if link["used"] or expired or decision != "allow":
                return outcome(link["failure_redirect_uri"], {"success": "false"})
            link["used"] = True
            channel_id = runtime.state.next_id("chx-channel")
            now = runtime.state.clock.now().replace(tzinfo=None).isoformat(timespec="microseconds")
            resources["channels"][channel_id] = {
                "id": channel_id,
                "type": "channel",
                "attributes": {
                    "id": channel_id,
                    "title": link["title"] or "Airbnb",
                    "channel": AIRBNB_ADAPTER,
                    "currency": None,
                    "is_active": False,
                    "status": "pending",
                    "settings": link["settings"],
                    "rate_plans": [],
                    "properties": list(link["properties"]),
                    "actions": [],
                    "expected_removal_date": None,
                    "inserted_at": now,
                    "updated_at": now,
                    "group_id": link["group_id"],
                    "listings": airbnb_listings(channel_id),
                },
            }
        query = {"success": "true", "channel_id": channel_id}
        if link["token"] is not None:
            query["token"] = link["token"]
        return outcome(link["redirect_uri"], query)


def outcome(target: str | None, query: dict[str, str]) -> Response:
    if not target:
        return JSONResponse(query)
    separator = "&" if "?" in target else "?"
    return RedirectResponse(f"{target}{separator}{urlencode(query)}", status_code=303)
