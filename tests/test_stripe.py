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


def test_stripe_balance_transaction_of_captured_charge(clients):
    """The partial capture creates the charge's balance transaction, fee as in test mode."""
    provider, management = clients
    intent = provider.post(
        "/stripe/v1/payment_intents", headers=AUTH, data={**HOLD, "amount": "12000"}
    ).json()
    charges = management.get("/api/providers/stripe/state").json()["charges"]
    assert charges[intent["latest_charge"]]["balance_transaction"] is None  # not captured yet
    provider.post(
        f"/stripe/v1/payment_intents/{intent['id']}/capture",
        headers=AUTH,
        data={"amount_to_capture": "8000"},
    )
    state = management.get("/api/providers/stripe/state").json()
    transaction_id = state["charges"][intent["latest_charge"]]["balance_transaction"]
    assert transaction_id.startswith("txn_")

    transaction = provider.get(f"/stripe/v1/balance_transactions/{transaction_id}", headers=AUTH)
    assert transaction.status_code == 200
    body = transaction.json()
    assert (body["object"], body["type"], body["status"]) == (
        "balance_transaction", "charge", "pending"
    )
    assert (body["amount"], body["fee"], body["net"]) == (8000, 277, 7723)
    assert body["currency"] == "eur"
    assert body["source"] == intent["latest_charge"]
    assert body["fee_details"] == [
        {
            "amount": 277,
            "application": None,
            "currency": "eur",
            "description": "Stripe processing fees",
            "type": "stripe_fee",
        }
    ]
    assert body["available_on"] % 86400 == 0 and body["available_on"] > body["created"]

    automatic = provider.post(
        "/stripe/v1/payment_intents",
        headers=AUTH,
        data={**HOLD, "amount": "12000", "capture_method": "automatic"},
    ).json()
    state = management.get("/api/providers/stripe/state").json()
    second = state["charges"][automatic["latest_charge"]]["balance_transaction"]
    fee = provider.get(f"/stripe/v1/balance_transactions/{second}", headers=AUTH).json()["fee"]
    assert fee == 403  # observed on Stripe test mode for 120.00 EUR with pm_card_visa

    missing = provider.get("/stripe/v1/balance_transactions/txn_missing", headers=AUTH)
    assert missing.status_code == 404
    assert missing.json()["error"] == {
        "type": "invalid_request_error",
        "code": "resource_missing",
        "message": "No such balance transaction: 'txn_missing'",
        "param": "id",
    }


def _customer(provider, name="PLAB customer"):
    return provider.post("/stripe/v1/customers", headers=AUTH, data={"name": name}).json()["id"]


def test_stripe_invoice_list_seeded_through_the_lab(clients):
    provider, _ = clients
    customer = _customer(provider)
    empty = provider.get(f"/stripe/v1/invoices?customer={customer}&limit=100", headers=AUTH)
    assert empty.json() == {"object": "list", "data": [], "has_more": False, "url": "/v1/invoices"}

    seeded = []
    for status in ("open", "paid", "draft"):
        response = provider.post(
            "/stripe/lab/invoices",
            json={
                "customer": customer,
                "amount": 4900,
                "status": status,
                "description": "Plan",
                "line_description": "Plan · month",
                "metadata": {"plan": "pro"},
            },
        )
        assert response.status_code == 201
        seeded.append(response.json())
    other = _customer(provider, "Other")
    provider.post("/stripe/lab/invoices", json={"customer": other, "amount": 100})

    listed = provider.get(f"/stripe/v1/invoices?customer={customer}", headers=AUTH).json()
    assert [item["id"] for item in listed["data"]] == [item["id"] for item in reversed(seeded)]
    draft, paid, opened = listed["data"]
    # The fields the API reads (subscription_read_service._invoice_row).
    assert (opened["status"], opened["amount_due"], opened["amount_paid"]) == ("open", 4900, 0)
    assert (paid["status"], paid["amount_paid"], paid["amount_remaining"]) == ("paid", 4900, 0)
    assert opened["number"].endswith("-0001") and paid["number"].endswith("-0002")
    assert opened["number"][:8] == paid["number"][:8]
    assert draft["number"] is None and draft["hosted_invoice_url"] is None
    assert opened["customer_name"] == "PLAB customer"
    assert opened["lines"]["data"][0]["description"] == "Plan · month"
    assert opened["metadata"] == {"plan": "pro"}
    for key in ("created", "period_start", "period_end", "currency"):
        assert opened[key] is not None

    assert provider.get(opened["hosted_invoice_url"]).status_code == 200
    pdf = provider.get(opened["invoice_pdf"])
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")

    first = provider.get(f"/stripe/v1/invoices?customer={customer}&limit=1", headers=AUTH).json()
    assert first["has_more"] is True and len(first["data"]) == 1
    rest = provider.get(
        f"/stripe/v1/invoices?customer={customer}&limit=10&starting_after={first['data'][0]['id']}",
        headers=AUTH,
    ).json()
    assert [item["id"] for item in rest["data"]] == [paid["id"], opened["id"]]
    assert rest["has_more"] is False
    only_paid = provider.get(
        f"/stripe/v1/invoices?customer={customer}&status=paid", headers=AUTH
    ).json()
    assert [item["id"] for item in only_paid["data"]] == [paid["id"]]
    assert len(provider.get("/stripe/v1/invoices", headers=AUTH).json()["data"]) == 4

    missing = provider.get("/stripe/v1/invoices?customer=cus_missing", headers=AUTH)
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "resource_missing"
    assert missing.json()["error"]["param"] == "customer"
    refused = provider.post("/stripe/lab/invoices", json={"customer": "cus_missing", "amount": 1})
    assert refused.status_code == 404
    invalid = provider.post("/stripe/lab/invoices", json={"customer": customer, "status": "x"})
    assert invalid.status_code == 422


def test_stripe_billing_portal_session(clients):
    provider, _ = clients
    customer = _customer(provider)
    data = {"customer": customer, "return_url": "https://example.com/plab-verify"}
    created = provider.post("/stripe/v1/billing_portal/sessions", headers=AUTH, data=data)
    assert created.status_code == 200
    session = created.json()
    assert session["id"].startswith("bps_")
    assert session["configuration"].startswith("bpc_")
    assert (session["object"], session["customer"], session["livemode"]) == (
        "billing_portal.session", customer, False
    )
    assert session["return_url"] == "https://example.com/plab-verify"
    for key in ("after_expiration", "customer_account", "flow", "locale", "on_behalf_of"):
        assert session[key] is None
    page = provider.get(session["url"])
    assert page.status_code == 200 and "https://example.com/plab-verify" in page.text
    again = provider.post("/stripe/v1/billing_portal/sessions", headers=AUTH, data=data).json()
    assert again["configuration"] == session["configuration"]
    assert again["id"] != session["id"]

    no_customer = provider.post(
        "/stripe/v1/billing_portal/sessions", headers=AUTH, data={"return_url": "https://x.test"}
    )
    assert no_customer.status_code == 400
    assert no_customer.json()["error"] == {
        "type": "invalid_request_error",
        "code": "parameter_missing",
        "message": "Must provide customer or customer_account.",
    }
    unknown = provider.post(
        "/stripe/v1/billing_portal/sessions", headers=AUTH, data={"customer": "cus_missing"}
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["param"] == "customer"
