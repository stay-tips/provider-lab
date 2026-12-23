from provider_lab.providers.stripe.routes import STRIPE_API_VERSION

AUTH = {"authorization": "Bearer sk_test_synthetic"}
#: An off-session hold as ``StripeSdkPaymentClient.create_off_session_hold`` sends it.
HOLD = {
    "currency": "eur",
    "payment_method": "pm_card_visa",
    "off_session": "true",
    "confirm": "true",
    "capture_method": "manual",
    "payment_method_types[0]": "card",
    "metadata[booking]": "booking-001",
}


def test_stripe_sdk_consumed_operations_and_idempotency(clients):
    provider, management = clients
    customer = provider.post(
        "/stripe/v1/customers", headers=AUTH, data={"email": "guest@example.invalid"}
    ).json()
    assert customer["id"].startswith("cus_")

    setup = provider.post(
        "/stripe/v1/setup_intents",
        headers=AUTH,
        data={
            "customer": customer["id"],
            "payment_method": "pm_card_visa",
            "usage": "off_session",
            "confirm": "true",
        },
    ).json()
    assert setup["client_secret"].startswith("seti_")
    assert setup["status"] == "succeeded"
    assert setup["payment_method"].startswith("pm_")

    intent_headers = {**AUTH, "idempotency-key": "booking-001"}
    hold = {**HOLD, "amount": "12000", "customer": customer["id"]}
    first = provider.post("/stripe/v1/payment_intents", headers=intent_headers, data=hold).json()
    assert (first["status"], first["amount_capturable"]) == ("requires_capture", 12000)
    assert first["metadata"] == {"booking": "booking-001"}
    assert first["payment_method"].startswith("pm_")
    repeated = provider.post(
        "/stripe/v1/payment_intents", headers=intent_headers, data=hold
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
        "/stripe/v1/payment_intents", headers=AUTH, data={**HOLD, "amount": "1000"}
    ).json()
    canceled = provider.post(
        f"/stripe/v1/payment_intents/{intent['id']}/cancel", headers=AUTH
    ).json()
    assert canceled["status"] == "canceled"
    for action in ("capture", "cancel"):
        refused = provider.post(
            f"/stripe/v1/payment_intents/{intent['id']}/{action}", headers=AUTH
        )
        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == "payment_intent_unexpected_state"
    missing = provider.get("/stripe/v1/payment_intents/pi_missing", headers=AUTH)
    assert missing.status_code == 404
    assert missing.json()["error"]["param"] == "intent"


def _captured_intent(provider, amount="10000"):
    intent = provider.post(
        "/stripe/v1/payment_intents", headers=AUTH, data={**HOLD, "amount": amount}
    ).json()
    provider.post(f"/stripe/v1/payment_intents/{intent['id']}/capture", headers=AUTH)
    return intent["id"]


def test_stripe_refund_create_partial_full_and_refusals(clients):
    provider, management = clients
    intent_id = _captured_intent(provider)
    headers = {**AUTH, "idempotency-key": "refund-001"}
    partial = provider.post(
        "/stripe/v1/refunds",
        headers=headers,
        data={"payment_intent": intent_id, "amount": "2500", "metadata[reason]": "lost_nights"},
    )
    assert partial.status_code == 200
    refund = partial.json()
    assert refund["id"].startswith("re_")
    assert (refund["object"], refund["status"], refund["amount"]) == ("refund", "succeeded", 2500)
    assert refund["metadata"] == {"reason": "lost_nights"}
    repeated = provider.post(
        "/stripe/v1/refunds", headers=headers, data={"payment_intent": intent_id, "amount": "2500"}
    ).json()
    assert repeated["id"] == refund["id"]

    too_large = provider.post(
        "/stripe/v1/refunds", headers=AUTH, data={"payment_intent": intent_id, "amount": "9000"}
    )
    assert too_large.status_code == 400
    assert "code" not in too_large.json()["error"]  # Stripe sends no code here
    assert too_large.json()["error"]["param"] == "amount"

    rest = provider.post("/stripe/v1/refunds", headers=AUTH, data={"payment_intent": intent_id})
    assert rest.json()["amount"] == 7500
    again = provider.post("/stripe/v1/refunds", headers=AUTH, data={"payment_intent": intent_id})
    assert again.json()["error"]["code"] == "charge_already_refunded"

    no_intent = provider.post("/stripe/v1/refunds", headers=AUTH, data={"amount": "100"})
    assert no_intent.status_code == 400
    assert "code" not in no_intent.json()["error"]
    missing = provider.post("/stripe/v1/refunds", headers=AUTH, data={"payment_intent": "pi_x"})
    assert missing.status_code == 404
    assert refund["id"] in management.get("/api/providers/stripe/state").json()["refunds"]


def test_stripe_api_version_is_pinned(clients):
    provider, _ = clients
    answered = provider.post("/stripe/v1/customers", headers=AUTH, data={})
    assert answered.headers["stripe-version"] == STRIPE_API_VERSION
    same = provider.post(
        "/stripe/v1/customers", headers={**AUTH, "stripe-version": STRIPE_API_VERSION}, data={}
    )
    assert same.status_code == 200
    other = provider.post(
        "/stripe/v1/customers", headers={**AUTH, "stripe-version": "2020-08-27"}, data={}
    )
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "api_version_mismatch"
