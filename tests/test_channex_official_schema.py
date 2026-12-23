"""The Lab's Channex channel responses validated against the official Channex OpenAPI.

The specification is the snapshot pinned in ``contracts/reference/channex/openapi`` (see
``sources.json`` for pages, date and hashes). Every response the scenarios below produce is
checked against the schema the specification declares for its operation and status code.

``format`` keywords (``uuid``, ``uri``) are not asserted: the Lab's ids are readable
``chx-...`` strings by design, while Channex issues UUIDs.
"""

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")
referencing = pytest.importorskip("referencing")

HEADERS = {"user-api-key": "synthetic", "content-type": "application/json"}
SPEC_DIR = Path(__file__).resolve().parents[1] / "contracts/reference/channex/openapi"
PREFIX = "/channex/api/v1"


def _load(name: str) -> dict:
    return json.loads((SPEC_DIR / name).read_text())


SPECS = {
    "channels": _load("channex-channels.openapi.json"),
    "public": _load("channex-public-api.openapi.json"),
}
REGISTRY = referencing.Registry().with_resources(
    (
        f"urn:channex:{key}",
        referencing.Resource.from_contents(spec, referencing.jsonschema.DRAFT202012),
    )
    for key, spec in SPECS.items()
)


def _pointer(*parts: str) -> str:
    return "/".join(part.replace("~", "~0").replace("/", "~1") for part in parts)


def assert_conforms(spec: str, method: str, path: str, response) -> None:
    operation = SPECS[spec]["paths"][path][method]
    status = str(response.status_code)
    assert status in operation["responses"], f"{method.upper()} {path} has no {status} response"
    ref = "#/" + _pointer(
        "paths", path, method, "responses", status, "content", "application/json", "schema"
    )
    validator = jsonschema.Draft202012Validator(
        {"$ref": f"urn:channex:{spec}{ref}"}, registry=REGISTRY
    )
    errors = sorted(validator.iter_errors(response.json()), key=lambda e: list(e.path))
    assert not errors, f"{method.upper()} {path} {status}: " + "; ".join(
        f"{list(e.path)}: {e.message}" for e in errors[:5]
    )


def _setup(provider):
    group = provider.post(f"{PREFIX}/groups", headers=HEADERS, json={"group": {"title": "T"}})
    prop = provider.post(f"{PREFIX}/properties", headers=HEADERS, json={"property": {"title": "H"}})
    room = provider.post(
        f"{PREFIX}/room_types",
        headers=HEADERS,
        json={
            "room_type": {
                "title": "R",
                "property_id": prop.json()["data"]["id"],
                "count_of_rooms": 1,
                "occ_adults": 2,
                "occ_children": 0,
                "occ_infants": 0,
            }
        },
    )
    plan = provider.post(
        f"{PREFIX}/rate_plans",
        headers=HEADERS,
        json={
            "rate_plan": {
                "title": "Base",
                "currency": "EUR",
                "property_id": prop.json()["data"]["id"],
                "room_type_id": room.json()["data"]["id"],
            }
        },
    )
    return group.json()["data"]["id"], prop.json()["data"]["id"], plan.json()["data"]["id"]


def test_hotel_id_channel_operations_conform(clients):
    provider, _ = clients
    group_id, property_id, plan_id = _setup(provider)
    probe = {"channel": "BookingCom", "settings": {"hotel_id": "1000002"}}
    bad_probe = {"channel": "Nope", "settings": {}}
    for path in ("/channels/test_connection", "/channels/mapping_details"):
        assert_conforms(
            "channels", "post", path, provider.post(PREFIX + path, headers=HEADERS, json=probe)
        )
        assert_conforms(
            "channels", "post", path, provider.post(PREFIX + path, headers=HEADERS, json=bad_probe)
        )
    not_ready = {"channel": "BookingCom", "settings": {"hotel_id": "1000009"}}
    for body in (probe, bad_probe, not_ready):
        assert_conforms(
            "channels",
            "post",
            "/channels/connection_details",
            provider.post(f"{PREFIX}/channels/connection_details", headers=HEADERS, json=body),
        )
    assert_conforms(
        "channels",
        "post",
        "/channels/mapping_details",
        provider.post(f"{PREFIX}/channels/mapping_details", headers=HEADERS, json=not_ready),
    )

    channel = {
        "channel": "BookingCom",
        "group_id": group_id,
        "properties": [property_id],
        "settings": {"hotel_id": "1000002"},
        "rate_plans": [
            {
                "rate_plan_id": plan_id,
                "settings": {
                    "room_type_code": 100000201,
                    "rate_plan_code": 500201,
                    "occupancy": 2,
                    "pricing_type": "OBP",
                    "primary_occ": True,
                    "readonly": False,
                },
            }
        ],
    }
    unknown_plan = [{**channel["rate_plans"][0], "rate_plan_id": "x"}]
    refused = provider.post(
        f"{PREFIX}/channels",
        headers=HEADERS,
        json={"channel": {**channel, "rate_plans": unknown_plan}},
    )
    assert_conforms("channels", "post", "/channels", refused)
    # An unusable group gets a body the official spec does not declare; the Lab answers what
    # staging answered on 2026-12-23 (STA-54), which wins over the spec.
    no_group = provider.post(
        f"{PREFIX}/channels", headers=HEADERS, json={"channel": {**channel, "group_id": "x"}}
    )
    assert no_group.json()["errors"]["code"] == "unprocessable_entity"
    created = provider.post(f"{PREFIX}/channels", headers=HEADERS, json={"channel": channel})
    assert_conforms("channels", "post", "/channels", created)
    channel_id = created.json()["data"]["id"]

    listed = provider.get(f"{PREFIX}/channels", headers=HEADERS)
    assert_conforms("channels", "get", "/channels", listed)
    for target in (channel_id, "missing"):
        assert_conforms(
            "channels",
            "get",
            "/channels/{id}",
            provider.get(f"{PREFIX}/channels/{target}", headers=HEADERS),
        )
        assert_conforms(
            "channels",
            "post",
            "/channels/{id}/activate",
            provider.post(f"{PREFIX}/channels/{target}/activate", headers=HEADERS),
        )
    assert_conforms(
        "channels",
        "get",
        "/channels/{channel_id}/action/listings",
        provider.get(f"{PREFIX}/channels/{channel_id}/action/listings", headers=HEADERS),
    )


def test_airbnb_operations_conform(clients):
    provider, _ = clients
    group_id, property_id, plan_id = _setup(provider)
    link = {
        "group_id": group_id,
        "properties": [property_id],
        "redirect_uri": "https://x.invalid/ok",
    }
    issued = provider.post(
        f"{PREFIX}/meta/airbnb/connection_link", headers=HEADERS, json={"connection_link": link}
    )
    assert_conforms("channels", "post", "/meta/airbnb/connection_link", issued)
    assert_conforms(
        "channels",
        "post",
        "/meta/airbnb/connection_link",
        provider.post(
            f"{PREFIX}/meta/airbnb/connection_link",
            headers=HEADERS,
            json={"connection_link": {**link, "properties": []}},
        ),
    )
    location = provider.get(issued.json()["data"]["attributes"]["url"], follow_redirects=False)
    channel_id = location.headers["location"].split("channel_id=")[1].split("&")[0]

    assert_conforms(
        "channels",
        "get",
        "/channels/{id}",
        provider.get(f"{PREFIX}/channels/{channel_id}", headers=HEADERS),
    )
    listings = provider.get(f"{PREFIX}/channels/{channel_id}/action/listings", headers=HEADERS)
    assert_conforms("channels", "get", "/channels/{channel_id}/action/listings", listings)
    listing_id = listings.json()["data"]["listing_id_dictionary"]["values"][0]["id"]
    mapping = {"mapping": {"rate_plan_id": plan_id, "settings": {"listing_id": listing_id}}}
    path = "/channels/{channel_id}/mappings"
    url = f"{PREFIX}/channels/{channel_id}/mappings"
    assert_conforms("channels", "post", path, provider.post(url, headers=HEADERS, json=mapping))
    assert_conforms("channels", "post", path, provider.post(url, headers=HEADERS, json=mapping))
    assert_conforms(
        "channels",
        "post",
        "/channels/{id}/activate",
        provider.post(f"{PREFIX}/channels/{channel_id}/activate", headers=HEADERS),
    )


def test_rate_plan_delete_conforms(clients):
    provider, _ = clients
    _, _, plan_id = _setup(provider)
    for _ in range(2):  # 200 then 404
        assert_conforms(
            "public",
            "delete",
            "/rate_plans/{id}",
            provider.delete(f"{PREFIX}/rate_plans/{plan_id}", headers=HEADERS),
        )


def test_public_api_resources_conform(clients):
    """Room types, rate plans, photos, webhooks and groups against ``Channex.io — Public API``."""
    provider, _ = clients
    group_id, property_id, plan_id = _setup(provider)
    room_id = provider.get(f"{PREFIX}/rate_plans/{plan_id}", headers=HEADERS).json()["data"][
        "relationships"
    ]["room_type"]["data"]["id"]
    checks = [
        (
            "get",
            "/room_types/{id}",
            provider.get(f"{PREFIX}/room_types/{room_id}", headers=HEADERS),
        ),
        ("get", "/room_types", provider.get(f"{PREFIX}/room_types", headers=HEADERS)),
        (
            "get",
            "/rate_plans/{id}",
            provider.get(f"{PREFIX}/rate_plans/{plan_id}", headers=HEADERS),
        ),
        ("get", "/rate_plans", provider.get(f"{PREFIX}/rate_plans", headers=HEADERS)),
        ("get", "/groups/{id}", provider.get(f"{PREFIX}/groups/{group_id}", headers=HEADERS)),
        (
            "post",
            "/photos",
            provider.post(
                f"{PREFIX}/photos",
                headers=HEADERS,
                json={"photo": {"property_id": property_id, "url": "https://x.invalid/p.jpg"}},
            ),
        ),
        ("get", "/photos", provider.get(f"{PREFIX}/photos", headers=HEADERS)),
        (
            "post",
            "/webhooks",
            provider.post(
                f"{PREFIX}/webhooks",
                headers=HEADERS,
                json={
                    "webhook": {
                        "property_id": property_id,
                        "callback_url": "https://example.com/plab-verify",
                        "event_mask": "*",
                    }
                },
            ),
        ),
        ("get", "/webhooks", provider.get(f"{PREFIX}/webhooks", headers=HEADERS)),
    ]
    failures = []
    for method, path, response in checks:
        try:
            assert_conforms("public", method, path, response)
        except AssertionError as error:
            failures.append(str(error)[:300])
    assert not failures, failures
