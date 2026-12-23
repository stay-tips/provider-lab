from datetime import datetime, timedelta

HEADERS = {"user-api-key": "synthetic", "content-type": "application/json"}


def test_channex_resource_and_ari_surface(clients):
    provider, management = clients

    prop = provider.post(
        "/channex/api/v1/properties",
        headers=HEADERS,
        json={"property": {"title": "Synthetic Hotel"}},
    )
    assert prop.status_code == 201
    property_id = prop.json()["data"]["id"]

    resources = [
        ("room_types", "room_type", "create_room_type"),
        ("rate_plans", "rate_plan", "create_rate_plan"),
        ("taxes", "tax", "create_tax"),
        ("tax_sets", "tax_set", "create_tax_set"),
        ("hotel_policies", "hotel_policy", "create_hotel_policy"),
        (
            "cancellation_policies",
            "cancellation_policy",
            "create_cancellation_policy",
        ),
    ]
    created = {}
    for path, wrapper, operation in resources:
        response = provider.post(
            f"/channex/api/v1/{path}",
            headers=HEADERS,
            json={wrapper: {"title": operation, "property_id": property_id}},
        )
        assert response.status_code == 201
        created[path] = response.json()["data"]["id"]

    assert provider.get("/channex/api/v1/properties", headers=HEADERS).json()["data"]
    assert provider.get(
        f"/channex/api/v1/tax_sets?filter[property_id]={property_id}", headers=HEADERS
    ).json()["data"]
    restrictions = provider.post(
        "/channex/api/v1/restrictions",
        headers=HEADERS,
        json={"values": [{"property_id": property_id, "rate": 10000}]},
    )
    assert restrictions.status_code == 200
    assert restrictions.json()["data"][0]["type"] == "task"
    assert restrictions.json()["meta"] == {"message": "Success"}
    day = {"date_from": "2027-02-21", "date_to": "2027-02-22"}
    room_type_id = created["room_types"]
    availability = provider.post(
        "/channex/api/v1/availability",
        headers=HEADERS,
        json={
            "values": [
                {"property_id": property_id, "room_type_id": room_type_id, "availability": 2, **day}
            ]
        },
    )
    assert availability.status_code == 200
    grid = provider.get(
        "/channex/api/v1/availability"
        f"?filter[property_id]={property_id}&filter[date][gte]=2027-02-22",
        headers=HEADERS,
    ).json()["data"]
    assert grid == {room_type_id: {"2027-02-22": 2}}

    state = management.get("/api/providers/channex/state").json()
    assert property_id in state["properties"]
    assert created["rate_plans"] in state["rate_plans"]


def test_channex_groups_messages_and_token(clients):
    provider, _ = clients
    group = provider.post(
        "/channex/api/v1/groups", headers=HEADERS, json={"group": {"title": "Roma"}}
    ).json()["data"]
    prop = provider.post(
        "/channex/api/v1/properties",
        headers=HEADERS,
        json={"property": {"title": "Hotel"}},
    ).json()["data"]
    association = f"/channex/api/v1/groups/{group['id']}/properties/{prop['id']}"
    added = provider.post(association, headers=HEADERS)
    assert added.status_code == 200
    assert added.json() == {"meta": {"message": "Success"}}
    again = provider.post(association, headers=HEADERS)
    assert again.status_code == 422
    assert again.json()["errors"]["code"] == "validation_error"

    token = provider.post(
        "/channex/api/v1/auth/one_time_token",
        headers=HEADERS,
        json={"one_time_token": {"property_id": prop["id"], "username": "dev"}},
    )
    assert token.status_code == 200
    assert token.json()["data"]["token"].startswith("chx-token-")
    missing_thread = "/channex/api/v1/message_threads/missing/messages"
    assert provider.get(missing_thread, headers=HEADERS).status_code == 404

    sent = provider.post(
        "/channex/api/v1/message_threads/thread-1/messages",
        headers=HEADERS,
        json={"message": {"message": "Hello"}},
    )
    assert sent.status_code == 201
    assert (
        provider.get("/channex/api/v1/message_threads/thread-1/messages", headers=HEADERS).json()[
            "meta"
        ]["total"]
        == 1
    )
    assert (
        provider.post("/channex/api/v1/message_threads/thread-1/close", headers=HEADERS).json()[
            "data"
        ]["attributes"]["is_closed"]
        is True
    )


def test_channex_requires_api_key(clients):
    provider, _ = clients
    refused = provider.get("/channex/api/v1/properties")
    assert refused.status_code == 401
    assert refused.json() == {"errors": {"code": "unauthorized", "title": "Unauthorized"}}


def test_channex_answers_like_staging(clients):
    """Shapes compared with Channex staging on 2026-12-23 (STA-51, scripts/verify_live.py)."""
    provider, _ = clients
    blank_title = provider.post(
        "/channex/api/v1/properties", headers=HEADERS, json={"property": {"currency": "EUR"}}
    )
    assert blank_title.status_code == 422
    assert blank_title.json()["errors"]["details"] == {"title": ["can't be blank"]}

    prop = provider.post(
        "/channex/api/v1/properties",
        headers=HEADERS,
        json={"property": {"title": "Hotel", "phone": "", "facilities": ["facility-wifi"]}},
    ).json()["data"]
    assert prop["type"] == "property"
    assert prop["attributes"]["id"] == prop["id"]
    assert prop["attributes"]["phone"] is None
    assert "facilities" not in prop["attributes"]

    room = provider.post(
        "/channex/api/v1/room_types",
        headers=HEADERS,
        json={"room_type": {"title": "Room", "property_id": prop["id"]}},
    ).json()["data"]
    assert room["type"] == "room_type"
    assert "property_id" not in room["attributes"]
    assert room["relationships"]["property"]["data"] == {"id": prop["id"], "type": "property"}

    plan = provider.post(
        "/channex/api/v1/rate_plans",
        headers=HEADERS,
        json={
            "rate_plan": {
                "title": "Base",
                "property_id": prop["id"],
                "room_type_id": room["id"],
                "options": [{"occupancy": 2, "is_primary": True, "rate": 10000}],
                "cancellation_policy_logic": "free",
            }
        },
    ).json()["data"]
    assert plan["attributes"]["options"][0]["rate"] == "100.00"
    assert "cancellation_policy_logic" not in plan["attributes"]
    assert plan["relationships"]["room_type"]["data"]["id"] == room["id"]

    facilities = provider.get("/channex/api/v1/property_facilities", headers=HEADERS).json()
    assert {f["attributes"]["title"] for f in facilities["data"]} == {"Wi-Fi", "Parking"}


def test_channex_booking_feed_can_be_seeded_through_dataset_control(clients):
    provider, management = clients
    imported = management.post(
        "/api/datasets/channex/booking_revisions/import?mode=replace",
        headers={"content-type": "text/csv"},
        content="id,acked,booking_id\nrevision-001,,booking-001\n",
    )
    assert imported.status_code == 200

    feed = provider.get("/channex/api/v1/booking_revisions/feed", headers=HEADERS).json()
    assert feed["data"][0]["id"] == "revision-001"
    assert (
        provider.post(
            "/channex/api/v1/booking_revisions/revision-001/ack", headers=HEADERS
        ).status_code
        == 200
    )
    assert (
        provider.get("/channex/api/v1/booking_revisions/feed", headers=HEADERS).json()["data"] == []
    )


def _property_with_plan(provider):
    group = provider.post(
        "/channex/api/v1/groups", headers=HEADERS, json={"group": {"title": "Tenant"}}
    ).json()["data"]
    prop = provider.post(
        "/channex/api/v1/properties", headers=HEADERS, json={"property": {"title": "Hotel"}}
    ).json()["data"]
    plan = provider.post(
        "/channex/api/v1/rate_plans",
        headers=HEADERS,
        json={"rate_plan": {"title": "Base", "property_id": prop["id"]}},
    ).json()["data"]
    return group["id"], prop["id"], plan["id"]


def test_channex_booking_com_hotel_id_scenario(clients):
    provider, management = clients
    group_id, property_id, plan_id = _property_with_plan(provider)
    check = {"channel": "BookingCom", "settings": {"hotel_id": "1000001"}}

    tested = provider.post("/channex/api/v1/channels/test_connection", headers=HEADERS, json=check)
    assert tested.json() == {"data": {"success": True, "errors": None}}
    not_ready = {"channel": "BookingCom", "settings": {"hotel_id": "1000009"}}
    assert provider.post(
        "/channex/api/v1/channels/test_connection", headers=HEADERS, json=not_ready
    ).json() == {"data": {"success": False, "errors": None}}
    unknown = {"channel": "BookingCom", "settings": {"hotel_id": "404"}}
    assert provider.post(
        "/channex/api/v1/channels/test_connection", headers=HEADERS, json=unknown
    ).json() == {"data": {"success": False, "errors": None}}

    details = provider.post(
        "/channex/api/v1/channels/mapping_details", headers=HEADERS, json=check
    ).json()["data"]
    assert details["pricing_type"] == "Standard"
    room = details["rooms"][0]
    assert room["rates"][0]["id"] == 500101
    connection = provider.post(
        "/channex/api/v1/channels/connection_details", headers=HEADERS, json=check
    ).json()["data"]
    assert connection["attributes"]["currency"] == "EUR"

    channel = {
        "channel": "BookingCom",
        "group_id": group_id,
        "title": "Booking.com 1000001",
        "properties": [property_id],
        "settings": {"hotel_id": "1000001"},
        "rate_plans": [
            {
                "rate_plan_id": plan_id,
                "settings": {"room_type_code": room["id"], "rate_plan_code": 500101},
            }
        ],
    }
    readonly = {
        **channel,
        "rate_plans": [
            {
                **channel["rate_plans"][0],
                "settings": {"room_type_code": room["id"], "rate_plan_code": 500102},
            }
        ],
    }
    refused = provider.post("/channex/api/v1/channels", headers=HEADERS, json={"channel": readonly})
    assert refused.status_code == 422
    assert "rate_plans.0.settings" in refused.json()["errors"]["details"]

    created = provider.post("/channex/api/v1/channels", headers=HEADERS, json={"channel": channel})
    assert created.status_code == 201
    channel_id = created.json()["data"]["id"]
    assert created.json()["data"]["attributes"]["is_active"] is False

    activated = provider.post(f"/channex/api/v1/channels/{channel_id}/activate", headers=HEADERS)
    assert activated.status_code == 200
    fetched = provider.get(f"/channex/api/v1/channels/{channel_id}", headers=HEADERS).json()
    assert fetched["data"]["attributes"]["is_active"] is True
    listed = provider.get(
        f"/channex/api/v1/channels?filter[property_id]={property_id}", headers=HEADERS
    ).json()
    assert [c["id"] for c in listed["data"]] == [channel_id]
    assert channel_id in management.get("/api/providers/channex/state").json()["channels"]
    duplicate = provider.post(
        "/channex/api/v1/channels", headers=HEADERS, json={"channel": channel}
    )
    assert duplicate.json()["errors"]["details"]["settings.hotel_id"] == ["has already been taken"]


def test_channex_channel_without_mapping_cannot_be_activated(clients):
    provider, _ = clients
    group_id, property_id, _ = _property_with_plan(provider)
    channel = {
        "channel": "Expedia",
        "group_id": group_id,
        "properties": [property_id],
        "settings": {"hotel_id": "2000001"},
        "rate_plans": [],
    }
    channel_id = provider.post(
        "/channex/api/v1/channels", headers=HEADERS, json={"channel": channel}
    ).json()["data"]["id"]
    assert (
        provider.post(
            f"/channex/api/v1/channels/{channel_id}/activate", headers=HEADERS
        ).status_code
        == 422
    )
    assert provider.get("/channex/api/v1/channels/missing", headers=HEADERS).status_code == 404


def test_channex_airbnb_authorization_link_scenario(clients):
    provider, _ = clients
    group_id, property_id, plan_id = _property_with_plan(provider)
    link = {
        "group_id": group_id,
        "properties": [property_id],
        "redirect_uri": "https://app.example.invalid/channels",
        "failure_redirect_uri": "https://app.example.invalid/channels",
        "token": "session-1",
    }
    url = provider.post(
        "/channex/api/v1/meta/airbnb/connection_link",
        headers=HEADERS,
        json={"connection_link": link},
    ).json()["data"]["attributes"]["url"]

    consent = provider.get(url, follow_redirects=False)
    assert consent.status_code == 303
    location = consent.headers["location"]
    assert location.startswith("https://app.example.invalid/channels?success=true&channel_id=")
    channel_id = location.split("channel_id=")[1].split("&")[0]
    assert location.endswith("&token=session-1")
    assert provider.get(url, follow_redirects=False).headers["location"].endswith("?success=false")

    channel = provider.get(f"/channex/api/v1/channels/{channel_id}", headers=HEADERS).json()
    attributes = channel["data"]["attributes"]
    assert attributes["channel"] == "AirBNB"
    assert attributes["properties"] == [property_id]
    assert attributes["is_active"] is False
    assert "listings" not in attributes and "group_id" not in attributes
    assert channel["data"]["relationships"]["group"]["data"]["id"] == group_id

    listings = provider.get(
        f"/channex/api/v1/channels/{channel_id}/action/listings", headers=HEADERS
    ).json()["data"]["listing_id_dictionary"]["values"]
    assert {"id", "title", "type", "city", "country_code", "quality_status"} <= set(listings[0])

    mapping = {"rate_plan_id": plan_id, "settings": {"listing_id": listings[0]["id"]}}
    mapped = provider.post(
        f"/channex/api/v1/channels/{channel_id}/mappings",
        headers=HEADERS,
        json={"mapping": mapping},
    )
    assert mapped.status_code == 200
    assert mapped.json()["data"]["type"] == "channel_rate_plan"
    again = provider.post(
        f"/channex/api/v1/channels/{channel_id}/mappings",
        headers=HEADERS,
        json={"mapping": mapping},
    )
    assert again.status_code == 422
    assert (
        provider.post(
            f"/channex/api/v1/channels/{channel_id}/activate", headers=HEADERS
        ).status_code
        == 200
    )


def test_channex_airbnb_link_denied_and_expired(clients):
    provider, management = clients
    group_id, property_id, _ = _property_with_plan(provider)
    link = {
        "group_id": group_id,
        "properties": [property_id],
        "redirect_uri": "https://app.example.invalid/ok",
        "failure_redirect_uri": "https://app.example.invalid/ko",
    }

    def new_link():
        return provider.post(
            "/channex/api/v1/meta/airbnb/connection_link",
            headers=HEADERS,
            json={"connection_link": link},
        ).json()["data"]["attributes"]["url"]

    denied = provider.get(new_link() + "?decision=deny", follow_redirects=False)
    assert denied.headers["location"] == "https://app.example.invalid/ko?success=false"

    url = new_link()
    now = datetime.fromisoformat(management.get("/api/clock").json()["now"])
    later = now + timedelta(hours=2, seconds=1)
    assert management.put("/api/clock", json={"now": later.isoformat()}).status_code == 200
    expired = provider.get(url, follow_redirects=False)
    assert expired.headers["location"] == "https://app.example.invalid/ko?success=false"

    invalid = provider.post(
        "/channex/api/v1/meta/airbnb/connection_link",
        headers=HEADERS,
        json={"connection_link": {**link, "group_id": "unknown"}},
    )
    assert invalid.status_code == 422


def test_channex_vrbo_channel_is_a_resource_without_hotel_id_check(clients):
    provider, _ = clients
    group_id, property_id, plan_id = _property_with_plan(provider)
    check = {"channel": "VRBO", "settings": {"hotel_id": "1"}}
    assert (
        provider.post(
            "/channex/api/v1/channels/test_connection", headers=HEADERS, json=check
        ).status_code
        == 422
    )
    channel = {
        "channel": "VRBO",
        "group_id": group_id,
        "properties": [property_id],
        "rate_plans": [{"rate_plan_id": plan_id, "settings": {"listing_id": "vrbo-1"}}],
    }
    created = provider.post("/channex/api/v1/channels", headers=HEADERS, json={"channel": channel})
    assert created.status_code == 201
    channel_id = created.json()["data"]["id"]
    assert (
        provider.get(
            f"/channex/api/v1/channels/{channel_id}/action/listings", headers=HEADERS
        ).status_code
        == 400
    )


def test_channex_single_resource_reads(clients):
    provider, management = clients
    _, property_id, plan_id = _property_with_plan(provider)
    assert (
        provider.get(f"/channex/api/v1/properties/{property_id}", headers=HEADERS).json()["data"][
            "id"
        ]
        == property_id
    )
    assert provider.get("/channex/api/v1/properties/unknown", headers=HEADERS).status_code == 404
    assert provider.get(f"/channex/api/v1/rate_plans/{plan_id}", headers=HEADERS).status_code == 200
    assert (
        provider.delete(f"/channex/api/v1/rate_plans/{plan_id}", headers=HEADERS).status_code == 200
    )
    assert provider.get(f"/channex/api/v1/rate_plans/{plan_id}", headers=HEADERS).status_code == 404

    management.post(
        "/api/datasets/channex/booking_revisions/import?mode=replace",
        headers={"content-type": "text/csv"},
        content="id,booking_id\nrevision-002,booking-002\n",
    )
    revision = provider.get("/channex/api/v1/booking_revisions/revision-002", headers=HEADERS)
    assert revision.json()["data"]["booking_id"] == "booking-002"
    assert (
        provider.get("/channex/api/v1/booking_revisions/feed", headers=HEADERS).status_code == 200
    )
