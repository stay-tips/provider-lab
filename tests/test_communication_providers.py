import base64

BEARER = {"authorization": "Bearer synthetic"}
BASIC = {"authorization": "Basic " + base64.b64encode(b"AC123:secret").decode()}


def test_ciaobooking_resources_and_ari(clients):
    provider, management = clients
    created = provider.post(
        "/ciaobooking/v1/properties", headers=BEARER, json={"name": "Synthetic Hotel"}
    )
    assert created.status_code == 201
    property_id = created.json()["id"]
    updated = provider.put(
        f"/ciaobooking/v1/properties/{property_id}",
        headers=BEARER,
        json={"name": "Updated Hotel"},
    )
    assert updated.json()["name"] == "Updated Hotel"

    room = provider.post(
        "/ciaobooking/v1/room-types",
        headers=BEARER,
        json={"property_id": property_id, "name": "Double"},
    ).json()
    rate = provider.post(
        "/ciaobooking/v1/rate-plans",
        headers=BEARER,
        json={"room_type_id": room["id"], "name": "Flexible"},
    )
    assert rate.status_code == 201

    pushed = provider.post(
        "/ciaobooking/v1/availability",
        headers=BEARER,
        json={"entries": [{"room_id": room["id"], "date": "2026-08-11", "available": 2}]},
    )
    assert pushed.status_code == 202
    pulled = provider.get(
        f"/ciaobooking/v1/availability/{room['id']}?date_from=2026-08-11&date_to=2026-08-11",
        headers=BEARER,
    )
    assert pulled.json()["entries"][0]["available"] == 2
    assert management.get("/api/providers/ciaobooking").json()["counts"]["properties"] == 1


def test_twilio_message_lifecycle(clients):
    provider, _ = clients
    created = provider.post(
        "/twilio/2010-04-01/Accounts/AC123/Messages.json",
        headers=BASIC,
        data={"To": "+393331234567", "From": "+39021234567", "Body": "Codice 123456"},
    )
    assert created.status_code == 201
    sid = created.json()["sid"]
    assert created.json()["status"] == "queued"
    fetched = provider.get(f"/twilio/2010-04-01/Accounts/AC123/Messages/{sid}.json", headers=BASIC)
    assert fetched.json()["status"] == "delivered"


def test_meta_whatsapp_text_and_template_messages(clients):
    provider, _ = clients
    text = provider.post(
        "/whatsapp/v21.0/phone-123/messages",
        headers=BEARER,
        json={
            "messaging_product": "whatsapp",
            "to": "393331234567",
            "type": "text",
            "text": {"body": "Benvenuto"},
        },
    )
    assert text.status_code == 200
    assert text.json()["messages"][0]["id"].startswith("wamid-")

    template = provider.post(
        "/whatsapp/v21.0/phone-123/messages",
        headers=BEARER,
        json={
            "messaging_product": "whatsapp",
            "to": "393331234567",
            "type": "template",
            "template": {"name": "booking_confirmed", "language": {"code": "it"}},
        },
    )
    assert template.status_code == 200


def test_slack_incoming_webhook(clients):
    provider, management = clients
    response = provider.post(
        "/slack/webhook/services/T000/B000/secret",
        json={"text": "Synthetic operational alert", "blocks": []},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert management.get("/api/providers/slack").json()["counts"]["deliveries"] == 1
