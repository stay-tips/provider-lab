AUTH = {"authorization": "Bearer sk_test_synthetic"}


def test_stripe_sdk_consumed_operations_and_idempotency(clients):
    provider, management = clients
    customer = provider.post(
        "/stripe/v1/customers", headers=AUTH, data={"email": "guest@example.invalid"}
    ).json()
    assert customer["id"].startswith("cus_")

    setup = provider.post(
        "/stripe/v1/setup_intents", headers=AUTH, data={"customer": customer["id"]}
    ).json()
    assert setup["client_secret"].startswith("seti_")

    intent_headers = {**AUTH, "idempotency-key": "booking-001"}
    first = provider.post(
        "/stripe/v1/payment_intents",
        headers=intent_headers,
        data={"amount": "12000", "currency": "eur", "capture_method": "manual"},
    ).json()
    repeated = provider.post(
        "/stripe/v1/payment_intents",
        headers=intent_headers,
        data={"amount": "12000", "currency": "eur", "capture_method": "manual"},
    ).json()
    assert repeated["id"] == first["id"]

    retrieved = provider.get(f"/stripe/v1/payment_intents/{first['id']}", headers=AUTH)
    assert retrieved.json()["amount"] == 12000
    captured = provider.post(
        f"/stripe/v1/payment_intents/{first['id']}/capture",
        headers=AUTH,
        data={"amount_to_capture": "12000"},
    ).json()
    assert captured["status"] == "succeeded"

    transfer = provider.post(
        "/stripe/v1/transfers",
        headers=AUTH,
        data={"amount": "5000", "currency": "eur", "destination": "acct_synthetic"},
    ).json()
    assert transfer["object"] == "transfer"
    assert management.get("/api/providers/stripe/state").json()["transfers"]


def test_stripe_cancel_and_missing_resource_error(clients):
    provider, _ = clients
    intent = provider.post(
        "/stripe/v1/payment_intents", headers=AUTH, data={"amount": "1000"}
    ).json()
    canceled = provider.post(
        f"/stripe/v1/payment_intents/{intent['id']}/cancel", headers=AUTH
    ).json()
    assert canceled["status"] == "canceled"
    assert provider.get("/stripe/v1/payment_intents/pi_missing", headers=AUTH).status_code == 404
