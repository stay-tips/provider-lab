"""Channex resources as staging stores and answers them (measured on 2026-12-23, STA-54).

Every resource is kept in ``runtime.state.resources["channex"][collection][id]`` as::

    {"id": ..., "type": ..., "attributes": {...}, "links": {"property": ..., "room_type": ...}}

``attributes`` holds the full attribute set Channex returns, defaults included, in staging's
key order; ``links`` holds the parent identifiers that Channex answers as ``relationships``.
The views below rebuild the JSON:API document of each collection, so a property shows its
current policies, tax sets, groups and photos.

The defaults, required attributes and error bodies come from the answers of Channex staging to
``scripts/verify_live.py --live`` and from the official pages pinned in
``contracts/reference/channex/docs`` (see ``consumed-surface.yaml`` for the verdict of every
operation).
"""

import copy
import json
import uuid
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DATA = Path(__file__).with_name("data")
#: Stable namespace for the Lab's own UUIDs (applications, account, users).
LAB_NAMESPACE = uuid.UUID("5d6c2f8e-6b53-4a4e-9a0c-3f0f6c1a7b10")

#: The account behind the Lab API key (the user Channex embeds in groups and properties).
LAB_USER = {
    "attributes": {
        "id": str(uuid.uuid5(LAB_NAMESPACE, "user")),
        "name": "Provider Lab",
        "email": "provider-lab@example.invalid",
    },
    "id": str(uuid.uuid5(LAB_NAMESPACE, "user")),
    "type": "user",
}
BILLING_ACCOUNT_ID = str(uuid.uuid5(LAB_NAMESPACE, "billing_account"))
ORGANIZATION_ID = str(uuid.uuid5(LAB_NAMESPACE, "organization"))

WEEK = 7
#: Webhook events accepted in ``event_mask`` (docs webhook-collection, "List of webhook events").
WEBHOOK_EVENTS = frozenset(
    {
        "ari",
        "booking",
        "booking_new",
        "booking_modification",
        "booking_cancellation",
        "booking_unmapped_room",
        "booking_unmapped_rate",
        "non_acked_booking",
        "message",
        "sync_error",
        "sync_warning",
        "rate_error",
        "reservation_request",
        "alteration_request",
        "accepted_reservation",
        "declined_reservation",
        "inquiry",
        "review",
        "updated_review",
        "new_channel",
        "updated_channel",
        "disconnect_channel",
        "disconnect_listing",
        "activate_channel",
        "deactivate_channel",
        "channel_removal_warning",
        "property_removal_warning",
        "message_thread_booking_assigned",
    }
)
#: ``property_type`` values Channex files under the ``vacation_rental`` category.
VACATION_RENTAL_TYPES = frozenset(
    {"apartment", "villa", "house", "holiday_home", "cottage", "chalet", "bungalow", "studio"}
)


@cache
def snapshot(name: str) -> dict[str, Any]:
    """A catalogue read from Channex staging (``data/<name>.json``)."""
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


# -- Errors -----------------------------------------------------------------------------------


def error(code: str, title: str, details: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"code": code, "title": title}
    if details is not None:
        body["details"] = details
    return {"errors": body}


def validation_error(details: dict[str, list[str]]) -> dict[str, Any]:
    return error("validation_error", "Validation Error", details)


def bad_request(details: Any = None) -> dict[str, Any]:
    return error("bad_request", "Bad Request", details)


def not_found() -> dict[str, Any]:
    return error("resource_not_found", "Resource Not Found")


def forbidden() -> dict[str, Any]:
    return error("forbidden", "Forbidden")


def success() -> dict[str, Any]:
    return {"meta": {"message": "Success"}}


def blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == []


def missing(attributes: dict[str, Any], names: tuple[str, ...]) -> dict[str, list[str]]:
    return {name: ["can't be blank"] for name in names if blank(attributes.get(name))}


# -- Value normalisation ----------------------------------------------------------------------


def blank_to_null(value: Any) -> Any:
    """Channex stores blank strings as ``null`` (``phone: ""`` comes back as ``null``)."""
    if isinstance(value, str) and value == "":
        return None
    if isinstance(value, dict):
        return {key: blank_to_null(child) for key, child in value.items()}
    return value


def minor_to_decimal(rate: Any) -> Any:
    """Rates sent as integers are minor units (10000 -> "100.00"); strings are kept as given."""
    if isinstance(rate, bool) or rate is None:
        return rate
    if isinstance(rate, int):
        return f"{rate / 100:.2f}"
    if isinstance(rate, float):
        return f"{rate:.2f}"
    return decimal_string(rate)


def decimal_string(value: Any, places: int = 2) -> Any:
    """``"10"``, ``10`` -> ``"10.00"`` (tax rates, fees)."""
    if value is None or isinstance(value, bool):
        return value
    try:
        return f"{Decimal(str(value)):.{places}f}"
    except InvalidOperation:
        return value


def coordinate(value: Any) -> Any:
    """Latitude and longitude come back with seven decimals ("43.7696" -> "43.7696000")."""
    if blank(value):
        return None
    return decimal_string(value, 7)


def merge(stored: dict[str, Any], sent: dict[str, Any], fields: tuple[str, ...]) -> None:
    for key in fields:
        if key in sent:
            stored[key] = blank_to_null(copy.deepcopy(sent[key]))


def short(resource: dict[str, Any]) -> dict[str, Any]:
    """The ``{attributes: {id, title}, id, type}`` form used inside relationships."""
    return {
        "attributes": {"id": resource["id"], "title": resource["attributes"].get("title")},
        "id": resource["id"],
        "type": resource["type"],
    }


def link(kind: str, resource_id: str | None) -> dict[str, Any]:
    return {"data": {"id": resource_id, "type": kind} if resource_id else None}


# -- Properties -------------------------------------------------------------------------------

PROPERTY_FIELDS = (
    "state",
    "address",
    "title",
    "currency",
    "email",
    "city",
    "country",
    "timezone",
    "phone",
    "logo_url",
    "property_type",
    "website",
    "zip_code",
    "location_precision",
)
PROPERTY_SETTINGS = {
    "min_stay_type": "both",
    "allow_availability_autoupdate": True,
    "allow_availability_autoupdate_on_cancellation": True,
    "allow_availability_autoupdate_on_confirmation": True,
    "allow_availability_autoupdate_on_modification": True,
    "cut_off_days": 0,
    "cut_off_time": "00:00:00",
    "max_day_advance": None,
    "max_price": None,
    "min_price": None,
    "state_length": 500,
}


def new_property(property_id: str) -> dict[str, Any]:
    attributes = {
        "id": property_id,
        "state": None,
        "address": None,
        "title": None,
        "content": {"description": None, "photos": [], "important_information": None},
        "currency": None,
        "email": None,
        "city": None,
        "country": None,
        "settings": dict(PROPERTY_SETTINGS),
        "timezone": None,
        "property_category": "hotel",
        "latitude": None,
        "longitude": None,
        "phone": None,
        "is_active": True,
        "expected_removal_date": None,
        "logo_url": None,
        "max_count_of_occupancies": 18,
        "max_count_of_rate_plans": 400,
        "max_count_of_room_types": 50,
        "min_stay_type": "both",
        "default_cancellation_policy_id": None,
        "hotel_policy_id": None,
        "acc_channels_count": 0,
        "default_tax_set_id": None,
        "location_precision": 500,
        "max_count_of_users": 20,
        "property_type": None,
        "website": None,
        "zip_code": None,
    }
    return {"id": property_id, "type": "property", "attributes": attributes, "links": {}}


def apply_property(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, PROPERTY_FIELDS)
    for key in ("latitude", "longitude"):
        if key in sent:
            attributes[key] = coordinate(sent[key])
    content = sent.get("content")
    if isinstance(content, dict):
        # ``content`` is replaced as a whole: a key left out comes back null (staging).
        for key in ("description", "important_information"):
            attributes["content"][key] = blank_to_null(content.get(key))
    settings = sent.get("settings")
    if isinstance(settings, dict):
        attributes["settings"].update(blank_to_null(settings))
        if "min_stay_type" in settings:
            attributes["min_stay_type"] = settings["min_stay_type"]
    if "min_stay_type" in sent:
        attributes["min_stay_type"] = sent["min_stay_type"]
        attributes["settings"]["min_stay_type"] = sent["min_stay_type"]
    if attributes["property_type"] in VACATION_RENTAL_TYPES:
        attributes["property_category"] = "vacation_rental"
    elif attributes["property_type"]:
        attributes["property_category"] = "hotel"
    for key in ("default_cancellation_policy_id", "default_tax_set_id", "hotel_policy_id"):
        if key in sent:
            attributes[key] = sent[key] or None
    if "facilities" in sent:  # accepted, not returned in the attributes
        stored["links"]["facilities"] = list(sent.get("facilities") or [])


# -- Room types -------------------------------------------------------------------------------

ROOM_TYPE_REQUIRED = ("title", "occ_adults", "occ_children", "occ_infants", "count_of_rooms")
ROOM_TYPE_FIELDS = (
    "title",
    "occ_adults",
    "occ_children",
    "occ_infants",
    "capacity",
    "count_of_rooms",
    "default_occupancy",
    "room_kind",
    "meta",
    "codes",
    "position",
)


def new_room_type(room_type_id: str) -> dict[str, Any]:
    attributes = {
        "id": room_type_id,
        "meta": None,
        "position": 0,
        "title": None,
        "content": {"description": None, "photos": []},
        "codes": None,
        "occ_adults": None,
        "occ_children": None,
        "occ_infants": None,
        "capacity": None,
        "count_of_rooms": None,
        "default_occupancy": None,
        "room_kind": "room",
    }
    return {
        "id": room_type_id,
        "type": "room_type",
        "attributes": attributes,
        "links": {"facilities": []},
    }


def apply_room_type(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, ROOM_TYPE_FIELDS)
    content = sent.get("content")
    if isinstance(content, dict) and "description" in content:
        attributes["content"]["description"] = blank_to_null(content["description"])
    if attributes["default_occupancy"] is None and attributes["occ_adults"] is not None:
        attributes["default_occupancy"] = attributes["occ_adults"]
    if "facilities" in sent:
        stored["links"]["facilities"] = list(sent.get("facilities") or [])
    if sent.get("property_id"):
        stored["links"]["property"] = sent["property_id"]


# -- Rate plans -------------------------------------------------------------------------------

INHERIT_FLAGS = (
    "inherit_availability_offset",
    "inherit_closed_to_arrival",
    "inherit_closed_to_departure",
    "inherit_max_availability",
    "inherit_max_stay",
    "inherit_min_stay_arrival",
    "inherit_min_stay_through",
    "inherit_rate",
    "inherit_stop_sell",
)
WEEKLY = {
    "min_stay_through": 1,
    "closed_to_arrival": False,
    "closed_to_departure": False,
    "max_stay": 0,
    "min_stay_arrival": 1,
    "stop_sell": False,
}
RATE_PLAN_FIELDS = (
    "title",
    "currency",
    "meta",
    "auto_rate_settings",
    "meal_type",
    "rate_mode",
    "sell_mode",
    "ui_read_only",
    *INHERIT_FLAGS,
)
#: Attributes accepted on a rate plan but neither stored nor returned (STA-51).
RATE_PLAN_IGNORED = (
    "cancellation_policy_logic",
    "cancellation_policy_deadline",
    "cancellation_policy_deadline_type",
    "cancellation_policy_mode",
    "cancellation_policy_penalty",
    "guarantee_payment_policy",
    "_tax_info",
)


def new_rate_plan(rate_plan_id: str) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "id": rate_plan_id,
        "meta": None,
        "options": [],
        "title": None,
        "currency": None,
        "min_stay_through": [1] * WEEK,
        "auto_rate_settings": None,
        "closed_to_arrival": [False] * WEEK,
        "closed_to_departure": [False] * WEEK,
        "max_stay": [0] * WEEK,
        "min_stay_arrival": [1] * WEEK,
        "stop_sell": [False] * WEEK,
        "cancellation_policy_id": None,
        "children_fee": "0.00",
        "infant_fee": "0.00",
        **dict.fromkeys(INHERIT_FLAGS, False),
        "meal_type": None,
        "rate_mode": "manual",
        "sell_mode": "per_room",
        "tax_set_id": None,
        "ui_read_only": False,
    }
    return {"id": rate_plan_id, "type": "rate_plan", "attributes": attributes, "links": {}}


def rate_option(option: dict[str, Any], option_id: str) -> dict[str, Any]:
    return {
        "id": option_id,
        "occupancy": option.get("occupancy"),
        "is_primary": bool(option.get("is_primary", False)),
        "rate": minor_to_decimal(option.get("rate", 0)),
        "derived_option": option.get("derived_option"),
        **{flag: bool(option.get(flag, False)) for flag in INHERIT_FLAGS},
        "rate_category_id": option.get("rate_category_id"),
    }


def apply_rate_plan(stored: dict[str, Any], sent: dict[str, Any], next_id: Any) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, RATE_PLAN_FIELDS)
    for key in WEEKLY:
        value = sent.get(key)
        if isinstance(value, list) and len(value) == WEEK:
            attributes[key] = list(value)
        elif value is not None and not isinstance(value, list):
            attributes[key] = [value] * WEEK
    for key in ("children_fee", "infant_fee"):
        if key in sent:
            attributes[key] = decimal_string(sent[key])
    for key in ("cancellation_policy_id", "tax_set_id"):
        if key in sent:
            attributes[key] = sent[key] or None
    if isinstance(sent.get("options"), list):
        existing = {o["occupancy"]: o["id"] for o in attributes["options"]}
        attributes["options"] = [
            rate_option(option, existing.get(option.get("occupancy")) or next_id())
            for option in sent["options"]
            if isinstance(option, dict)
        ]
    for key in ("property_id", "room_type_id"):
        if sent.get(key):
            stored["links"][key.removesuffix("_id")] = sent[key]


def primary_rate(rate_plan: dict[str, Any]) -> str:
    options = rate_plan["attributes"]["options"]
    primary = next((o for o in options if o["is_primary"]), options[0] if options else None)
    return primary["rate"] if primary else "0.00"


# -- Taxes and tax sets -----------------------------------------------------------------------

TAX_FIELDS = (
    "title",
    "currency",
    "is_inclusive",
    "applicable_after",
    "applicable_before",
    "applicable_date_ranges",
    "logic",
    "max_nights",
    "skip_nights",
)


def new_tax(tax_id: str) -> dict[str, Any]:
    attributes = {
        "id": tax_id,
        "type": "tax",
        "title": None,
        "currency": None,
        "is_inclusive": False,
        "rate": None,
        "applicable_after": None,
        "applicable_before": None,
        "applicable_date_ranges": [],
        "logic": None,
        "max_nights": None,
        "skip_nights": None,
    }
    return {"id": tax_id, "type": "tax", "attributes": attributes, "links": {}}


def tax_errors(attributes: dict[str, Any]) -> dict[str, list[str]]:
    required = ["title", "rate", "logic"]
    if attributes.get("logic") != "percent":
        required.insert(1, "currency")
    return missing(attributes, tuple(required))


def apply_tax(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, TAX_FIELDS)
    if "type" in sent:
        attributes["type"] = sent["type"] or "tax"
    if "rate" in sent:
        attributes["rate"] = decimal_string(sent["rate"])
    if attributes["applicable_date_ranges"] is None:
        attributes["applicable_date_ranges"] = []
    if sent.get("property_id"):
        stored["links"]["property"] = sent["property_id"]


def new_tax_set(tax_set_id: str) -> dict[str, Any]:
    attributes = {
        "id": tax_set_id,
        "taxes": [],
        "title": None,
        "currency": None,
        "associated_rate_plan_ids": [],
    }
    return {"id": tax_set_id, "type": "tax_set", "attributes": attributes, "links": {"taxes": []}}


def apply_tax_set(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, ("title", "currency"))
    if isinstance(sent.get("associated_rate_plan_ids"), list):
        attributes["associated_rate_plan_ids"] = list(sent["associated_rate_plan_ids"])
    if isinstance(sent.get("taxes"), list):
        stored["links"]["taxes"] = [
            str(t.get("id") if isinstance(t, dict) else t) for t in sent["taxes"]
        ]
    if sent.get("property_id"):
        stored["links"]["property"] = sent["property_id"]


def embedded_tax(tax: dict[str, Any], level: int = 0) -> dict[str, Any]:
    attributes = dict(tax["attributes"])
    attributes.pop("id")
    tax_type = attributes.pop("type")
    return {"id": tax["id"], "type": tax_type, "level": level, "taxes": [], **attributes}


# -- Policies ---------------------------------------------------------------------------------

HOTEL_POLICY_REQUIRED = (
    "title",
    "currency",
    "parking_reservation",
    "parking_type",
    "smoking_policy",
    "internet_access_type",
    "internet_access_coverage",
    "pets_policy",
    "checkin_from_time",
    "checkin_to_time",
    "checkout_from_time",
    "checkout_to_time",
    "max_count_of_guests",
)
HOTEL_POLICY_DEFAULTS = {
    "title": None,
    "currency": None,
    "parking_reservation": None,
    "parking_type": None,
    "smoking_policy": None,
    "internet_access_type": None,
    "internet_access_coverage": None,
    "internet_access_cost": None,
    "parking_is_private": False,
    "parking_cost": None,
    "pets_policy": None,
    "pets_non_refundable_fee": None,
    "pets_refundable_deposit": None,
    "checkin_from_time": None,
    "checkin_to_time": None,
    "checkout_from_time": None,
    "checkout_to_time": None,
    "children_max_age": None,
    "cleaning_practices_description": None,
    "enhanced_cleaning_practices": False,
    "infant_max_age": None,
    "is_adults_only": False,
    "max_count_of_guests": None,
    "partner_hygiene_link": None,
    "self_checkin_checkout": False,
}


def new_hotel_policy(policy_id: str) -> dict[str, Any]:
    attributes = {"id": policy_id, **HOTEL_POLICY_DEFAULTS}
    return {"id": policy_id, "type": "hotel_policy", "attributes": attributes, "links": {}}


def apply_hotel_policy(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, tuple(HOTEL_POLICY_DEFAULTS))
    if attributes["pets_policy"] == "not_allowed":
        # Staging drops the pet fees of a property that does not accept pets.
        attributes["pets_non_refundable_fee"] = None
        attributes["pets_refundable_deposit"] = None
    if sent.get("property_id"):
        stored["links"]["property"] = sent["property_id"]


CANCELLATION_REQUIRED = ("currency", "guarantee_payment_policy", "cancellation_policy_logic")
CANCELLATION_DEFAULTS = {
    "title": None,
    "currency": None,
    "guarantee_payment_policy": None,
    "after_reservation_cancellation_logic": "free",
    "cancellation_policy_logic": None,
    "cancellation_policy_mode": None,
    "non_show_policy": "default",
    "cancellation_policy_deadline": None,
    "cancellation_policy_deadline_type": None,
    "guarantee_payment_amount": None,
    "guarantee_collected_at_days": -1,
    "cancellation_policy_penalty": None,
    "after_reservation_cancellation_amount": None,
    "associated_rate_plan_ids": [],
}


def new_cancellation_policy(policy_id: str) -> dict[str, Any]:
    attributes = {"id": policy_id, **copy.deepcopy(CANCELLATION_DEFAULTS)}
    return {"id": policy_id, "type": "cancellation_policy", "attributes": attributes, "links": {}}


def apply_cancellation_policy(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    attributes = stored["attributes"]
    merge(attributes, sent, tuple(CANCELLATION_DEFAULTS))
    penalty = attributes.get("cancellation_policy_penalty")
    if isinstance(penalty, int | float) and not isinstance(penalty, bool):
        attributes["cancellation_policy_penalty"] = str(penalty)
    if sent.get("property_id"):
        stored["links"]["property"] = sent["property_id"]


# -- Photos -----------------------------------------------------------------------------------


def new_photo(photo_id: str, sent: dict[str, Any], position: int) -> dict[str, Any]:
    attributes = {
        "id": photo_id,
        "position": position,
        "description": blank_to_null(sent.get("description")),
        "author": blank_to_null(sent.get("author")),
        "kind": sent.get("kind") or "photo",
        "url": sent.get("url"),
        "property_id": sent.get("property_id"),
        "room_type_id": sent.get("room_type_id"),
    }
    return {"id": photo_id, "type": "photo", "attributes": attributes, "links": {}}


def apply_photo(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    merge(stored["attributes"], sent, ("description", "author", "kind", "url", "position"))


# -- Webhooks ---------------------------------------------------------------------------------

WEBHOOK_FIELDS = (
    "send_data",
    "headers",
    "is_active",
    "callback_url",
    "event_mask",
    "is_global",
    "is_signed",
    "request_params",
    "signing_key_id",
)


def new_webhook(webhook_id: str) -> dict[str, Any]:
    attributes = {
        "id": webhook_id,
        "protected": False,
        "send_data": True,
        "headers": {},
        "is_active": True,
        "callback_url": None,
        "event_mask": None,
        "is_global": False,
        "is_signed": False,
        "request_params": {},
        "signing_key_id": None,
    }
    return {"id": webhook_id, "type": "webhook", "attributes": attributes, "links": {}}


def webhook_errors(attributes: dict[str, Any], *, creating: bool) -> dict[str, list[str]]:
    details = missing(attributes, ("callback_url", "event_mask")) if creating else {}
    url = attributes.get("callback_url")
    if "callback_url" not in details and url is not None:
        problems = callback_url_problems(str(url))
        if problems:
            details["callback_url"] = ["; ".join(problems)]
    mask = attributes.get("event_mask")
    if "event_mask" not in details and mask is not None and mask != "*":
        invalid = [e for e in str(mask).split(";") if e.strip() not in WEBHOOK_EVENTS]
        if invalid:
            details["event_mask"] = [f"contains invalid events: {';'.join(invalid)}"]
    return details


def callback_url_problems(url: str) -> list[str]:
    """The checks behind staging's ``callback_url`` message (``https`` on port 443 only)."""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        port = -1
    problems = []
    if parsed.scheme != "https" or port not in (None, 443):
        problems.append("invalid port, 443 is expected")
    if not parsed.hostname:
        problems.append("is missing a host")
    if not parsed.scheme:
        problems.append("is missing a scheme (e.g. https)")
    return problems


def apply_webhook(stored: dict[str, Any], sent: dict[str, Any]) -> None:
    merge(stored["attributes"], sent, WEBHOOK_FIELDS)
    for key in ("headers", "request_params"):
        if stored["attributes"][key] is None:
            stored["attributes"][key] = {}
    if "property_id" in sent:
        stored["links"]["property"] = sent["property_id"]


# -- Groups -----------------------------------------------------------------------------------


def new_group(group_id: str) -> dict[str, Any]:
    return {"id": group_id, "type": "group", "attributes": {"id": group_id, "title": None}}


# -- Applications -----------------------------------------------------------------------------

MESSAGES_APPLICATION = "channex_messages"


def applications() -> list[dict[str, Any]]:
    """The application catalogue (``GET /applications``), with the Lab's own stable ids."""
    return [
        {
            "attributes": {**app, "id": application_id(app["code"])},
            "id": application_id(app["code"]),
            "type": "application",
        }
        for app in snapshot("applications")["data"]
    ]


def application_id(code: str) -> str:
    return str(uuid.uuid5(LAB_NAMESPACE, f"application:{code}"))
