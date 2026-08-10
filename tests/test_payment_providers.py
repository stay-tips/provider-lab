import base64

BASIC = "Basic " + base64.b64encode(b"synthetic:secret").decode()
BEARER = {"authorization": "Bearer synthetic"}


def test_paypal_oauth_order_capture_and_webhook_verification(clients):
    provider, management = clients
    token = provider.post(
        "/paypal/v1/oauth2/token",
        headers={"authorization": BASIC, "content-type": "application/x-www-form-urlencoded"},
        content="grant_type=client_credentials",
    )
    assert token.status_code == 200
    access_token = token.json()["access_token"]

    created = provider.post(
        "/paypal/v2/checkout/orders",
        headers={"authorization": f"Bearer {access_token}"},
        json={
            "intent": "CAPTURE",
            "purchase_units": [
                {"reference_id": "booking-1", "amount": {"currency_code": "EUR", "value": "99.00"}}
            ],
        },
    )
    assert created.status_code == 201
    order_id = created.json()["id"]
    assert any(link["rel"] == "approve" for link in created.json()["links"])
    assert provider.get(f"/paypal/v2/checkout/orders/{order_id}", headers=BEARER).status_code == 200

    captured = provider.post(f"/paypal/v2/checkout/orders/{order_id}/capture", headers=BEARER)
    assert captured.status_code == 201
    assert captured.json()["status"] == "COMPLETED"

    verified = provider.post(
        "/paypal/v1/notifications/verify-webhook-signature",
        headers=BEARER,
        json={
            "auth_algo": "SHA256withRSA",
            "cert_url": "https://example.invalid/cert",
            "transmission_id": "delivery-1",
            "transmission_sig": "synthetic",
            "transmission_time": "2026-08-10T00:00:00Z",
            "webhook_id": "webhook-1",
            "webhook_event": {"event_type": "PAYMENT.CAPTURE.COMPLETED"},
        },
    )
    assert verified.json() == {"verification_status": "SUCCESS"}
    assert management.get("/api/providers/paypal").json()["counts"]["orders"] == 1


def test_klarna_session_authorization_and_capture(clients):
    provider, _ = clients
    headers = {"authorization": BASIC}
    created = provider.post(
        "/klarna/payments/v1/sessions",
        headers=headers,
        json={"purchase_country": "IT", "purchase_currency": "EUR", "order_amount": 12500},
    )
    assert created.status_code == 200
    session_id = created.json()["session_id"]
    assert created.json()["client_token"]

    order = provider.post(
        f"/klarna/payments/v1/authorizations/{session_id}/order",
        headers=headers,
        json={"order_amount": 12500},
    )
    assert order.status_code == 200
    order_id = order.json()["order_id"]
    assert (
        provider.get(f"/klarna/payments/v1/sessions/{session_id}", headers=headers).json()["status"]
        == "completed"
    )

    capture = provider.post(
        f"/klarna/ordermanagement/v1/orders/{order_id}/captures",
        headers=headers,
        json={"captured_amount": 12500},
    )
    assert capture.status_code == 201
    assert capture.json()["capture_id"]


def test_heylight_token_and_payment_link(clients):
    provider, _ = clients
    token = provider.post("/heylight/api/auth/v1/token/", json={"api_key": "synthetic"})
    assert token.status_code == 200
    created = provider.post(
        "/heylight/api/checkout/v1/payment-link/",
        headers={"authorization": f"Bearer {token.json()['token']}"},
        json={"amount": 20000, "currency": "EUR", "order_reference": "ST-BOOKING"},
    )
    assert created.status_code == 201
    assert created.json()["url"].endswith("/ST-BOOKING")


def test_monerium_order_lifecycle(clients):
    provider, _ = clients
    created = provider.post(
        "/monerium/orders",
        headers=BEARER,
        json={"kind": "transfer", "amount": "125.00", "currency": "EUR", "address": "0x123"},
    )
    assert created.status_code == 201
    order_id = created.json()["id"]
    assert created.json()["state"] == "pending"
    fetched = provider.get(f"/monerium/orders/{order_id}", headers=BEARER)
    assert fetched.json()["state"] == "processed"


def test_mollie_payment_create_and_refetch(clients):
    provider, _ = clients
    created = provider.post(
        "/mollie/v2/payments",
        headers=BEARER,
        json={
            "amount": {"currency": "EUR", "value": "88.00"},
            "description": "Synthetic owner transfer",
            "method": "banktransfer",
        },
    )
    assert created.status_code == 201
    payment_id = created.json()["id"]
    fetched = provider.get(f"/mollie/v2/payments/{payment_id}", headers=BEARER)
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "paid"
