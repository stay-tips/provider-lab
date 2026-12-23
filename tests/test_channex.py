"""Channex in the Lab: property sections, inventory, ARI, applications, messages, channels.

Expected shapes and errors are the ones Channex staging answered on 2026-12-23 (STA-51, STA-54,
``scripts/verify_live.py --live``).
"""

from datetime import datetime, timedelta

HEADERS = {"user-api-key": "synthetic", "content-type": "application/json"}
API = "/channex/api/v1"

ROOM = {"title": "Room", "count_of_rooms": 1, "occ_adults": 2, "occ_children": 0, "occ_infants": 0}
HOTEL_POLICY = {
    "title": "Policy",
    "currency": "EUR",
    "checkin_from_time": "15:00",
    "checkin_to_time": "23:00",
    "checkout_from_time": "07:00",
    "checkout_to_time": "10:00",
    "internet_access_type": "wifi",
    "internet_access_coverage": "entire_property",
    "parking_type": "none",
    "parking_reservation": "not_available",
    "pets_policy": "not_allowed",
    "pets_non_refundable_fee": "0.00",
    "smoking_policy": "no_smoking",
    "max_count_of_guests": 2,
}
CANCELLATION = {
    "title": "Cancellation",
    "currency": "EUR",
    "cancellation_policy_logic": "deadline",
    "cancellation_policy_mode": "nights",
    "cancellation_policy_deadline": 48,
    "cancellation_policy_deadline_type": "hours",
    "cancellation_policy_penalty": 1,
    "guarantee_payment_policy": "none",
}


def post(provider, path, wrapper=None, body=None):
    payload = {wrapper: body} if wrapper else body
    return provider.post(f"{API}{path}", headers=HEADERS, json=payload)


def setup(provider):
    """Group, property, room type and rate plan, as the API creates them."""
    group = post(provider, "/groups", "group", {"title": "Tenant"}).json()["data"]
    prop = post(
        provider,
        "/properties",
        "property",
        {
            "title": "Hotel",
            "currency": "EUR",
            "property_type": "apartment",
            "group_id": group["id"],
        },
    ).json()["data"]
    room = post(provider, "/room_types", "room_type", {**ROOM, "property_id": prop["id"]}).json()[
        "data"
    ]
    plan = post(
        provider,
        "/rate_plans",
        "rate_plan",
        {
            "title": "Base",
            "currency": "EUR",
            "property_id": prop["id"],
            "room_type_id": room["id"],
            "options": [{"occupancy": 2, "is_primary": True, "rate": 10000}],
        },
    ).json()["data"]
    return group["id"], prop["id"], room["id"], plan["id"]


# -- Property (Edit, Content, Settings) ------------------------------------------------------


def test_property_edit_content_and_settings(clients):
    provider, management = clients
    group = post(provider, "/groups", "group", {"title": "Roma"}).json()["data"]
    created = post(
        provider,
        "/properties",
        "property",
        {
            "title": "Casa Sintetica",
            "currency": "EUR",
            "property_type": "apartment",
            "email": "lab@example.invalid",
            "phone": "",
            "website": "https://example.invalid",
            "country": "IT",
            "state": "Toscana",
            "city": "Firenze",
            "address": "Via Sintetica 1",
            "zip_code": "50100",
            "timezone": "Europe/Rome",
            "latitude": "43.7696",
            "longitude": "11.2558",
            "group_id": group["id"],
            "facilities": ["facility"],
            "content": {
                "description": "Synthetic",
                "important_information": "Info",
                "photos": [{"url": "https://example.invalid/a.jpg", "author": "Lab"}],
            },
            "settings": {"min_stay_type": "arrival", "max_day_advance": 365},
        },
    )
    assert created.status_code == 201
    prop = created.json()["data"]
    attributes = prop["attributes"]
    assert prop["type"] == "property" and attributes["id"] == prop["id"]
    assert attributes["phone"] is None and "facilities" not in attributes
    assert attributes["latitude"] == "43.7696000"
    assert attributes["property_category"] == "vacation_rental"
    assert attributes["min_stay_type"] == "arrival"
    assert attributes["settings"]["max_day_advance"] == 365
    assert attributes["settings"]["allow_availability_autoupdate"] is True
    assert attributes["content"]["important_information"] == "Info"
    photo = attributes["content"]["photos"][0]
    assert photo["position"] == 0 and photo["room_type_id"] is None
    assert set(prop["relationships"]) == {
        "users",
        "groups",
        "hotel_policies",
        "cancellation_policies",
        "tax_sets",
    }
    assert prop["relationships"]["groups"]["data"][0]["attributes"]["title"] == "Roma"

    updated = provider.put(
        f"{API}/properties/{prop['id']}",
        headers=HEADERS,
        json={"property": {"content": {"photos": [{"id": photo["id"], "is_removed": True}]}}},
    ).json()["data"]
    assert updated["attributes"]["content"]["photos"] == []
    listed = provider.get(f"{API}/properties", headers=HEADERS).json()
    assert set(listed["data"][0]["relationships"]) == {"users", "groups"}
    assert listed["meta"] == {
        "total": 1,
        "limit": 10,
        "order_by": "title",
        "page": 1,
        "order_direction": "asc",
    }
    options = provider.get(f"{API}/properties/options", headers=HEADERS).json()["data"]
    assert options[0]["attributes"]["group_ids"] == [group["id"]]

    blank_title = post(provider, "/properties", "property", {"currency": "EUR"})
    assert blank_title.status_code == 422
    assert blank_title.json()["errors"]["details"] == {"title": ["can't be blank"]}
    assert prop["id"] in management.get("/api/providers/channex/state").json()["properties"]


def test_property_deletion_takes_its_children(clients):
    provider, _ = clients
    group_id, property_id, room_id, plan_id = setup(provider)
    tax = post(
        provider,
        "/taxes",
        "tax",
        {"title": "IVA", "property_id": property_id, "rate": 10, "logic": "percent"},
    ).json()["data"]
    assert provider.delete(f"{API}/properties/{property_id}", headers=HEADERS).status_code == 200
    assert provider.get(f"{API}/properties/{property_id}", headers=HEADERS).status_code == 404
    # Children go with the property; reading them is forbidden afterwards.
    assert provider.get(f"{API}/taxes/{tax['id']}", headers=HEADERS).status_code == 403
    assert provider.get(f"{API}/rate_plans/{plan_id}", headers=HEADERS).status_code == 403
    group = provider.get(f"{API}/groups/{group_id}", headers=HEADERS).json()["data"]
    assert group["relationships"]["properties"]["data"] == []
    assert provider.delete(f"{API}/groups/{group_id}", headers=HEADERS).status_code == 200
    assert provider.delete(f"{API}/groups/{group_id}", headers=HEADERS).status_code == 404


# -- Policies, taxes, tax sets ---------------------------------------------------------------


def test_policies_taxes_and_tax_sets(clients):
    provider, _ = clients
    _, property_id, _, plan_id = setup(provider)
    refused = post(provider, "/hotel_policies", "hotel_policy", {"property_id": property_id})
    assert refused.status_code == 422
    assert len(refused.json()["errors"]["details"]) == 13
    policy = post(
        provider, "/hotel_policies", "hotel_policy", {**HOTEL_POLICY, "property_id": property_id}
    ).json()["data"]
    assert policy["attributes"]["pets_non_refundable_fee"] is None
    assert policy["attributes"]["self_checkin_checkout"] is False
    assert "relationships" not in policy

    cancellation = post(
        provider,
        "/cancellation_policies",
        "cancellation_policy",
        {**CANCELLATION, "property_id": property_id},
    ).json()["data"]
    assert cancellation["attributes"]["cancellation_policy_penalty"] == "1"
    assert cancellation["attributes"]["associated_rate_plan_ids"] == [plan_id]
    plan = provider.get(f"{API}/rate_plans/{plan_id}", headers=HEADERS).json()["data"]
    assert plan["attributes"]["cancellation_policy_id"] == cancellation["id"]

    assert post(provider, "/taxes", "tax", {"property_id": property_id}).json()["errors"][
        "details"
    ] == {
        "title": ["can't be blank"],
        "currency": ["can't be blank"],
        "rate": ["can't be blank"],
        "logic": ["can't be blank"],
    }
    tax = post(
        provider,
        "/taxes",
        "tax",
        {"title": "IVA", "property_id": property_id, "rate": "10", "logic": "percent"},
    ).json()["data"]
    assert tax["attributes"]["rate"] == "10.00" and tax["attributes"]["type"] == "tax"
    tax_set = post(
        provider,
        "/tax_sets",
        "tax_set",
        {
            "title": "IVA set",
            "property_id": property_id,
            "currency": "EUR",
            "taxes": [{"id": tax["id"]}],
            "associated_rate_plan_ids": [plan_id],
        },
    ).json()["data"]
    assert tax_set["attributes"]["taxes"][0]["level"] == 0
    renamed = provider.put(
        f"{API}/taxes/{tax['id']}", headers=HEADERS, json={"tax": {"title": "IVA 2"}}
    )
    assert renamed.status_code == 200
    embedded = provider.get(f"{API}/tax_sets/{tax_set['id']}", headers=HEADERS).json()["data"]
    assert embedded["attributes"]["taxes"][0]["title"] == "IVA 2"

    prop = provider.get(f"{API}/properties/{property_id}", headers=HEADERS).json()["data"]
    assert prop["attributes"]["default_tax_set_id"] == tax_set["id"]
    assert prop["attributes"]["default_cancellation_policy_id"] == cancellation["id"]
    assert prop["attributes"]["hotel_policy_id"] is None
    assert len(prop["relationships"]["hotel_policies"]["data"]) == 1

    used = provider.delete(f"{API}/taxes/{tax['id']}", headers=HEADERS)
    assert used.status_code == 422
    assert "tax_set_tax_relations" in used.json()["errors"]["details"]
    default = provider.delete(f"{API}/tax_sets/{tax_set['id']}", headers=HEADERS)
    assert default.status_code == 422 and default.json()["errors"]["code"] == "bad_request"
    for path in (f"hotel_policies/{policy['id']}", f"cancellation_policies/{cancellation['id']}"):
        assert provider.delete(f"{API}/{path}", headers=HEADERS).status_code == 200
    listed = provider.get(f"{API}/taxes?filter[property_id]={property_id}", headers=HEADERS).json()
    assert listed["meta"]["total"] == 1


# -- Photos and webhooks ---------------------------------------------------------------------


def test_photos_and_webhooks(clients):
    provider, _ = clients
    _, property_id, room_id, _ = setup(provider)
    missing = post(provider, "/photos", "photo", {"property_id": property_id})
    assert missing.status_code == 422
    assert missing.json()["errors"] == {
        "code": "bad_request",
        "title": "Bad Request",
        "details": {"photo": ["url is missing"]},
    }
    photo = post(
        provider,
        "/photos",
        "photo",
        {"property_id": property_id, "room_type_id": room_id, "url": "https://example.invalid/r"},
    ).json()["data"]
    room = provider.get(f"{API}/room_types/{room_id}", headers=HEADERS).json()["data"]
    assert room["attributes"]["content"]["photos"][0]["id"] == photo["id"]
    photos = provider.get(f"{API}/photos?filter[property_id]={property_id}", headers=HEADERS)
    assert photos.json()["meta"]["order_by"] == "inserted_at"
    assert provider.delete(f"{API}/photos/{photo['id']}", headers=HEADERS).status_code == 200

    wrong = post(
        provider,
        "/webhooks",
        "webhook",
        {"property_id": property_id, "callback_url": "not a url", "event_mask": "booking,message"},
    ).json()["errors"]["details"]
    assert wrong == {
        "callback_url": [
            "invalid port, 443 is expected; is missing a host; is missing a scheme (e.g. https)"
        ],
        "event_mask": ["contains invalid events: booking,message"],
    }
    webhook = post(
        provider,
        "/webhooks",
        "webhook",
        {
            "property_id": property_id,
            "callback_url": "https://example.com/plab-verify",
            "event_mask": "booking;message",
            "is_active": False,
        },
    )
    assert webhook.status_code == 201
    data = webhook.json()["data"]
    assert data["attributes"]["protected"] is False
    assert set(data["relationships"]) == {"property", "billing_account", "organization"}
    updated = provider.put(
        f"{API}/webhooks/{data['id']}",
        headers=HEADERS,
        json={"webhook": {"event_mask": "booking_new;ari"}},
    )
    assert updated.json()["data"]["attributes"]["event_mask"] == "booking_new;ari"
    listed = provider.get(f"{API}/webhooks?filter[property_id]={property_id}", headers=HEADERS)
    assert listed.json()["meta"]["order_direction"] == "desc"
    assert provider.delete(f"{API}/webhooks/{data['id']}", headers=HEADERS).status_code == 200
    assert provider.delete(f"{API}/webhooks/{data['id']}", headers=HEADERS).status_code == 404


# -- Room types, rate plans, ARI -------------------------------------------------------------


def test_inventory_and_ari(clients):
    provider, management = clients
    _, property_id, room_id, plan_id = setup(provider)
    refused = post(provider, "/room_types", "room_type", {"property_id": property_id})
    assert list(refused.json()["errors"]["details"]) == [
        "title",
        "occ_adults",
        "occ_children",
        "occ_infants",
        "count_of_rooms",
    ]
    assert post(provider, "/rate_plans", "rate_plan", {"property_id": property_id}).json()[
        "errors"
    ]["details"] == {"room_type_id": ["can't be blank"]}
    plan = provider.get(f"{API}/rate_plans/{plan_id}", headers=HEADERS).json()["data"]
    assert plan["attributes"]["options"][0]["rate"] == "100.00"
    assert plan["attributes"]["stop_sell"] == [False] * 7
    assert plan["relationships"]["room_type"]["data"]["id"] == room_id
    rooms = provider.get(
        f"{API}/room_types/options?filter[property_id]={property_id}", headers=HEADERS
    )
    assert rooms.json()["data"][0]["attributes"]["default_occupancy"] == 2
    rates = provider.get(
        f"{API}/rate_plans/options?filter[property_id]={property_id}", headers=HEADERS
    )
    assert rates.json()["data"][0]["attributes"]["meal_type"] == "none"

    days = {"date_from": "2027-02-21", "date_to": "2027-02-23"}
    pushed = post(
        provider,
        "/availability",
        body={
            "values": [
                {"property_id": property_id, "room_type_id": room_id, "availability": 1, **days}
            ]
        },
    ).json()
    assert pushed["data"][0]["type"] == "task" and pushed["meta"] == {"message": "Success"}
    warned = post(
        provider,
        "/availability",
        body={"values": [{"property_id": property_id, "room_type_id": room_id, "availability": 1}]},
    ).json()
    assert warned["data"] == []
    assert warned["meta"]["warnings"][0]["warning"] == {
        "date": ["Should be included field date or fields pair date_from-date_to"]
    }
    post(
        provider,
        "/restrictions",
        body={
            "values": [
                {
                    "property_id": property_id,
                    "rate_plan_id": plan_id,
                    "rate": 11000,
                    "min_stay_arrival": 2,
                    **days,
                },
                {
                    "property_id": property_id,
                    "rate_plan_id": plan_id,
                    "date": "2027-02-21",
                    "rate": "120.50",
                },
            ]
        },
    )
    negative = post(
        provider,
        "/restrictions",
        body={"values": [{"rate_plan_id": plan_id, "min_stay_arrival": -3, **days}]},
    ).json()
    assert negative["meta"]["warnings"][0]["warning"] == {
        "min_stay_arrival": ["must be greater than or equal to 1"]
    }

    window = "filter[date][gte]=2027-02-21&filter[date][lte]=2027-02-23"
    grid = provider.get(
        f"{API}/availability?filter[property_id]={property_id}&{window}", headers=HEADERS
    ).json()
    assert grid == {"data": {room_id: dict.fromkeys(["2027-02-21", "2027-02-22", "2027-02-23"], 1)}}
    no_date = provider.get(f"{API}/availability?filter[property_id]={property_id}", headers=HEADERS)
    assert no_date.status_code == 400 and no_date.json()["errors"]["details"] == [
        "date is required"
    ]
    no_names = provider.get(f"{API}/restrictions?{window}", headers=HEADERS)
    assert no_names.json()["errors"]["details"] == ["restrictions is required"]
    restrictions = provider.get(
        f"{API}/restrictions?filter[property_id]={property_id}&{window}"
        "&filter[restrictions]=rate,min_stay_arrival,availability",
        headers=HEADERS,
    ).json()["data"][plan_id]
    assert restrictions["2027-02-21"] == {
        "availability": 1,
        "min_stay_arrival": 2,
        "rate": "120.50",
        "unavailable_reasons": [],
    }
    assert restrictions["2027-02-22"]["rate"] == "110.00"

    assert provider.delete(f"{API}/room_types/{room_id}", headers=HEADERS).status_code == 200
    assert provider.get(f"{API}/rate_plans/{plan_id}", headers=HEADERS).status_code == 404
    assert "restrictions_grid" in management.get("/api/providers/channex/state").json()


def test_facility_catalogues_come_from_staging(clients):
    provider, _ = clients
    first = provider.get(f"{API}/property_facilities", headers=HEADERS).json()
    assert first["meta"]["total"] == 301 and len(first["data"]) == 10
    titles = {
        f["attributes"]["title"]
        for f in provider.get(
            f"{API}/property_facilities?pagination[limit]=100&pagination[page]=1", headers=HEADERS
        ).json()["data"]
    }
    assert "24-hour front desk" in titles
    rooms = provider.get(f"{API}/room_facilities/options", headers=HEADERS).json()["data"]
    assert len(rooms) == 191


# -- Applications and messages -----------------------------------------------------------------


def test_messages_app_gates_the_message_threads(clients):
    provider, _ = clients
    _, property_id, _, _ = setup(provider)
    threads = f"{API}/message_threads?filter[property_id]={property_id}"
    assert provider.get(threads, headers=HEADERS).json() == {
        "errors": {"code": "forbidden", "title": "Forbidden"}
    }
    apps = provider.get(f"{API}/applications", headers=HEADERS).json()["data"]
    assert "channex_messages" in {a["attributes"]["code"] for a in apps}

    install = {"property_id": property_id, "application_code": "channex_messages"}
    installed = post(provider, "/applications/install", "application_installation", install)
    assert installed.status_code == 200
    installation = installed.json()["data"]
    assert installation["type"] == "application_installation"
    assert installation["attributes"]["is_active"] is True
    again = post(provider, "/applications/install", "application_installation", install)
    assert again.status_code == 422
    unknown = {**install, "application_code": "nope"}
    assert (
        post(provider, "/applications/install", "application_installation", unknown).status_code
        == 404
    )
    listed = provider.get(f"{API}/applications/installed", headers=HEADERS).json()["data"]
    assert listed[0]["attributes"]["relationships"] == {"rate_plans": {"data": []}}

    empty = provider.get(threads, headers=HEADERS).json()
    assert empty["data"] == [] and empty["meta"]["order_by"] == "last_message_received_at"
    unknown_thread = post(
        provider, "/message_threads/missing/messages", "message", {"message": "x"}
    )
    assert unknown_thread.status_code == 404

    guest = provider.post(
        "/channex/lab/guest_messages",
        json={"property_id": property_id, "message": "Ciao", "title": "Guest"},
    )
    thread_id = guest.json()["data"]["thread_id"]
    sent = post(provider, f"/message_threads/{thread_id}/messages", "message", {"message": "Hello"})
    assert sent.status_code == 200
    assert sent.json()["data"]["attributes"]["sender"] == "property"
    messages = provider.get(f"{API}/message_threads/{thread_id}/messages", headers=HEADERS).json()
    assert messages["meta"]["total"] == 2
    assert messages["data"][0]["attributes"]["message"] == "Hello"
    thread = provider.get(f"{API}/message_threads/{thread_id}", headers=HEADERS).json()["data"]
    assert thread["attributes"]["message_count"] == 2
    assert thread["attributes"]["last_message"]["sender"] == "property"
    closed = provider.post(f"{API}/message_threads/{thread_id}/close", headers=HEADERS).json()
    assert closed["data"]["attributes"]["is_closed"] is True
    no_reply = provider.post(f"{API}/message_threads/{thread_id}/no_reply_needed", headers=HEADERS)
    assert no_reply.status_code == 200

    uninstall = f"{API}/applications/{installation['id']}/uninstall"
    assert provider.delete(uninstall, headers=HEADERS).json() == {"meta": {"message": "Success"}}
    assert provider.delete(uninstall, headers=HEADERS).status_code == 404
    assert provider.get(threads, headers=HEADERS).status_code == 403


# -- Groups, token, authentication, booking revisions ----------------------------------------


def test_channex_groups_and_token(clients):
    provider, _ = clients
    group = post(provider, "/groups", "group", {"title": "Roma"}).json()["data"]
    assert set(group["relationships"]) == {"users", "properties"}
    prop = post(provider, "/properties", "property", {"title": "Hotel"}).json()["data"]
    association = f"{API}/groups/{group['id']}/properties/{prop['id']}"
    added = provider.post(association, headers=HEADERS)
    assert added.status_code == 200
    assert added.json() == {"meta": {"message": "Success"}}
    again = provider.post(association, headers=HEADERS)
    assert again.status_code == 422
    assert again.json()["errors"]["code"] == "validation_error"
    last = provider.delete(association, headers=HEADERS)
    assert last.status_code == 400
    assert last.json()["errors"]["details"] == "Property must have at least one group"
    other = post(provider, "/groups", "group", {"title": "Milano"}).json()["data"]
    provider.post(f"{API}/groups/{other['id']}/properties/{prop['id']}", headers=HEADERS)
    assert provider.delete(association, headers=HEADERS).status_code == 200

    token = post(provider, "/auth/one_time_token", "one_time_token", {"property_id": prop["id"]})
    assert token.status_code == 200
    assert token.json()["data"]["token"].startswith("chx-token-")


def test_channex_requires_api_key(clients):
    provider, _ = clients
    refused = provider.get(f"{API}/properties")
    assert refused.status_code == 401
    assert refused.json() == {"errors": {"code": "unauthorized", "title": "Unauthorized"}}


def test_channex_booking_feed_can_be_seeded_through_dataset_control(clients):
    provider, management = clients
    imported = management.post(
        "/api/datasets/channex/booking_revisions/import?mode=replace",
        headers={"content-type": "text/csv"},
        content="id,acked,booking_id\nrevision-001,,booking-001\n",
    )
    assert imported.status_code == 200

    feed = provider.get(f"{API}/booking_revisions/feed", headers=HEADERS).json()
    assert feed["data"][0]["id"] == "revision-001"
    assert (
        provider.post(f"{API}/booking_revisions/revision-001/ack", headers=HEADERS).status_code
        == 200
    )
    assert provider.get(f"{API}/booking_revisions/feed", headers=HEADERS).json()["data"] == []
    revision = provider.get(f"{API}/booking_revisions/revision-001", headers=HEADERS)
    assert revision.json()["data"]["booking_id"] == "booking-001"


# -- Channels --------------------------------------------------------------------------------


def test_channex_booking_com_hotel_id_scenario(clients):
    provider, management = clients
    group_id, property_id, _, plan_id = setup(provider)
    check = {"channel": "BookingCom", "settings": {"hotel_id": "1000001"}}

    tested = post(provider, "/channels/test_connection", body=check)
    assert tested.json() == {"data": {"success": True, "errors": None}}
    not_ready = {"channel": "BookingCom", "settings": {"hotel_id": "1000009"}}
    assert post(provider, "/channels/test_connection", body=not_ready).json() == {
        "data": {"success": False, "errors": None}
    }
    no_hotel = post(
        provider, "/channels/test_connection", body={"channel": "BookingCom", "settings": {}}
    )
    assert no_hotel.status_code == 422
    assert no_hotel.json()["errors"]["details"] == {"settings": ["hotel_id is required"]}
    other = post(provider, "/channels/test_connection", body={"channel": "Nope", "settings": {}})
    assert other.json() == {"data": {"success": False, "errors": "implementation_not_defined"}}

    details = post(provider, "/channels/mapping_details", body=check).json()["data"]
    assert details["pricing_type"] == "Standard"
    room = details["rooms"][0]
    assert room["rates"][0]["id"] == 500101
    connection = post(provider, "/channels/connection_details", body=check).json()["data"]
    assert connection["attributes"]["currency"] == "EUR"
    assert connection["attributes"]["connection_status"] == "XML Active"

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
    refused = post(provider, "/channels", "channel", readonly)
    assert refused.status_code == 422
    assert "rate_plans.0.settings" in refused.json()["errors"]["details"]
    no_group = post(provider, "/channels", "channel", {**channel, "group_id": None})
    assert no_group.json()["errors"]["code"] == "unprocessable_entity"

    created = post(provider, "/channels", "channel", channel)
    assert created.status_code == 201
    data = created.json()["data"]
    channel_id = data["id"]
    assert data["attributes"]["is_active"] is False and "status" not in data["attributes"]
    assert data["attributes"]["actions"] == ["load_future_reservations"]

    assert provider.post(
        f"{API}/channels/{channel_id}/check_readiness", headers=HEADERS
    ).json() == {
        "data": [],
        "meta": {"message": "Success"},
    }
    assert (
        provider.post(f"{API}/channels/{channel_id}/activate", headers=HEADERS).status_code == 200
    )
    fetched = provider.get(f"{API}/channels/{channel_id}", headers=HEADERS).json()
    assert fetched["data"]["attributes"]["is_active"] is True
    assert fetched["data"]["relationships"]["known_mappings"] == {"data": []}
    listed = provider.get(
        f"{API}/channels?filter[property_id]={property_id}", headers=HEADERS
    ).json()
    assert [c["id"] for c in listed["data"]] == [channel_id]
    assert listed["meta"]["order_by"] == "title"
    assert channel_id in management.get("/api/providers/channex/state").json()["channels"]
    duplicate = post(provider, "/channels", "channel", channel)
    assert duplicate.json()["errors"]["details"]["settings"] == [
        "channel with the same settings already exists"
    ]

    renamed = provider.put(
        f"{API}/channels/{channel_id}", headers=HEADERS, json={"channel": {"title": "Renamed"}}
    ).json()["data"]
    assert renamed["attributes"]["title"] == "Renamed"
    bad_group = provider.put(
        f"{API}/channels/{channel_id}", headers=HEADERS, json={"channel": {"group_id": "nope"}}
    )
    assert bad_group.json()["errors"]["details"] == {"group_id": ["does not exist"]}
    assert (
        provider.post(f"{API}/channels/{channel_id}/deactivate", headers=HEADERS).status_code == 200
    )
    assert provider.delete(f"{API}/channels/{channel_id}", headers=HEADERS).status_code == 200
    assert provider.get(f"{API}/channels/{channel_id}", headers=HEADERS).status_code == 404
    assert provider.delete(f"{API}/channels/{channel_id}", headers=HEADERS).status_code == 404


def test_channel_activation_needs_a_ready_channel(clients):
    provider, _ = clients
    group_id, property_id, _, plan_id = setup(provider)
    expedia = {
        "channel": "Expedia",
        "group_id": group_id,
        "properties": [property_id],
        "settings": {"hotel_id": "2000001"},
        "rate_plans": [],
    }
    channel_id = post(provider, "/channels", "channel", expedia).json()["data"]["id"]
    not_ready = provider.post(f"{API}/channels/{channel_id}/activate", headers=HEADERS)
    assert not_ready.status_code == 422
    assert not_ready.json()["errors"]["details"] == {"channel": ["is not ready"]}

    open_channel = {
        "channel": "OpenChannel",
        "group_id": group_id,
        "title": "Open",
        "properties": [property_id],
        "settings": {"endpoint": "https://example.com/plab-verify", "hotel_code": "H"},
        "rate_plans": [{"rate_plan_id": plan_id, "settings": {"room_type_code": "R"}}],
    }
    created = post(provider, "/channels", "channel", open_channel).json()["data"]
    assert set(created["attributes"]["settings"]["mappingSettings"]["rooms"]) == {"R"}
    refused = provider.post(f"{API}/channels/{created['id']}/activate", headers=HEADERS)
    assert refused.json() == {"errors": "invalid_credentials"}
    assert provider.get(f"{API}/channels/missing", headers=HEADERS).status_code == 404


def test_channel_adapter_catalogue(clients):
    provider, _ = clients
    adapters = provider.get(f"{API}/channels/list", headers=HEADERS).json()["data"]
    codes = {a["code"] for a in adapters}
    # Staging lists Vrbo only by code: it is not offered for creation through the API.
    assert {"BookingCom", "AirBNB"} <= codes and "VRBO" not in codes
    vrbo = provider.get(f"{API}/channels/adapter?code=Vrbo", headers=HEADERS).json()["data"]
    assert vrbo["code"] == "VRBO" and vrbo["mapping_mode"] == "listing"
    assert provider.get(f"{API}/channels/adapter?code=HomeAway", headers=HEADERS).status_code == 404


def test_channex_airbnb_authorization_link_scenario(clients):
    provider, _ = clients
    group_id, property_id, _, plan_id = setup(provider)
    link = {
        "group_id": group_id,
        "properties": [property_id],
        "redirect_uri": "https://app.example.invalid/channels",
        "failure_redirect_uri": "https://app.example.invalid/channels",
        "token": "session-1",
    }
    url = post(provider, "/meta/airbnb/connection_link", "connection_link", link).json()["data"][
        "attributes"
    ]["url"]

    consent = provider.get(url, follow_redirects=False)
    assert consent.status_code == 303
    location = consent.headers["location"]
    assert location.startswith("https://app.example.invalid/channels?success=true&channel_id=")
    channel_id = location.split("channel_id=")[1].split("&")[0]
    assert location.endswith("&token=session-1")
    assert provider.get(url, follow_redirects=False).headers["location"].endswith("?success=false")

    channel = provider.get(f"{API}/channels/{channel_id}", headers=HEADERS).json()
    attributes = channel["data"]["attributes"]
    assert attributes["channel"] == "AirBNB"
    assert attributes["actions"] == ["enable_los_mode", "load_future_reservations"]
    assert attributes["properties"] == [property_id]
    assert attributes["is_active"] is False
    assert "listings" not in attributes and "group_id" not in attributes
    assert channel["data"]["relationships"]["group"]["data"]["id"] == group_id

    listings = provider.get(f"{API}/channels/{channel_id}/action/listings", headers=HEADERS).json()[
        "data"
    ]["listing_id_dictionary"]["values"]
    assert {"id", "title", "type", "city", "country_code", "quality_status"} <= set(listings[0])

    mapping = {"rate_plan_id": plan_id, "settings": {"listing_id": listings[0]["id"]}}
    mapped = post(provider, f"/channels/{channel_id}/mappings", "mapping", mapping)
    assert mapped.status_code == 200
    assert mapped.json()["data"]["type"] == "channel_rate_plan"
    again = post(provider, f"/channels/{channel_id}/mappings", "mapping", mapping)
    assert again.status_code == 422
    assert (
        provider.post(f"{API}/channels/{channel_id}/activate", headers=HEADERS).status_code == 200
    )


def test_channex_airbnb_link_denied_and_expired(clients):
    provider, management = clients
    group_id, property_id, _, _ = setup(provider)
    link = {
        "group_id": group_id,
        "properties": [property_id],
        "redirect_uri": "https://app.example.invalid/ok",
        "failure_redirect_uri": "https://app.example.invalid/ko",
    }

    def new_link():
        return post(provider, "/meta/airbnb/connection_link", "connection_link", link).json()[
            "data"
        ]["attributes"]["url"]

    denied = provider.get(new_link() + "?decision=deny", follow_redirects=False)
    assert denied.headers["location"] == "https://app.example.invalid/ko?success=false"

    url = new_link()
    now = datetime.fromisoformat(management.get("/api/clock").json()["now"])
    later = now + timedelta(hours=2, seconds=1)
    assert management.put("/api/clock", json={"now": later.isoformat()}).status_code == 200
    expired = provider.get(url, follow_redirects=False)
    assert expired.headers["location"] == "https://app.example.invalid/ko?success=false"

    invalid = post(
        provider, "/meta/airbnb/connection_link", "connection_link", {**link, "group_id": "unknown"}
    )
    assert invalid.status_code == 422


def test_channex_vrbo_is_refused_by_the_api_like_staging(clients):
    provider, _ = clients
    group_id, property_id, _, plan_id = setup(provider)
    channel = {
        "channel": "VRBO",
        "group_id": group_id,
        "properties": [property_id],
        "settings": {},
        "rate_plans": [{"rate_plan_id": plan_id, "settings": {"listing_id": "vrbo-1"}}],
    }
    created = post(provider, "/channels", "channel", channel)
    assert created.status_code == 422
    assert created.json()["errors"]["details"] == {"channel": ["is invalid"]}
    check = {"channel": "VRBO", "settings": {"hotel_id": "1"}}
    tested = post(provider, "/channels/test_connection", body=check).json()
    assert tested == {"data": {"success": False, "errors": "implementation_not_defined"}}
