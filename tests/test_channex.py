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
    assert (
        provider.post(
            "/channex/api/v1/restrictions",
            headers=HEADERS,
            json={"values": [{"property_id": property_id, "rate": 10000}]},
        ).status_code
        == 200
    )
    assert (
        provider.post(
            "/channex/api/v1/availability",
            headers=HEADERS,
            json={"values": [{"property_id": property_id, "availability": 2}]},
        ).status_code
        == 200
    )
    assert provider.get("/channex/api/v1/availability", headers=HEADERS).json()["data"]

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
    assert (
        provider.post(
            f"/channex/api/v1/groups/{group['id']}/properties/{prop['id']}", headers=HEADERS
        ).status_code
        == 200
    )

    token = provider.post(
        "/channex/api/v1/auth/one_time_token",
        headers=HEADERS,
        json={"one_time_token": {"property_id": prop["id"], "username": "dev"}},
    ).json()["data"]
    assert token["token"].startswith("chx-token-")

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
    assert provider.get("/channex/api/v1/properties").status_code == 401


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
