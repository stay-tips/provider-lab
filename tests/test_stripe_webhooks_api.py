"""Delivery proof against the Stay.Tips API started locally (STA-70), opt-in.

Skipped unless both variables are set, so it never runs in CI or in the nightly suite::

    PROVIDER_LAB_API_WEBHOOK_URL=http://127.0.0.1:18080/webhooks/stripe \\
    PROVIDER_LAB_API_WEBHOOK_SECRET=whsec_provider_lab_local \\
        .venv/bin/pytest tests/test_stripe_webhooks_api.py

The API must run with ``STRIPE_WEBHOOK_SECRET`` set to the same synthetic secret. The payment
is a declined card: ``payment_intent.created`` and ``charge.failed`` are events the API ignores,
``payment_intent.payment_failed`` is one it handles (for an intent it does not know it changes
nothing), so the proof leaves no payment behind and alerts no one.
"""

import os

import pytest

URL = os.environ.get("PROVIDER_LAB_API_WEBHOOK_URL")
SECRET = os.environ.get("PROVIDER_LAB_API_WEBHOOK_SECRET")
AUTH = {"authorization": "Bearer sk_test_synthetic"}

pytestmark = pytest.mark.skipif(
    not (URL and SECRET), reason="set PROVIDER_LAB_API_WEBHOOK_URL and _SECRET (API running)"
)


def deliver_declined_payment(provider, management):
    """A declined card through the Lab, its three events delivered to the API."""
    management.put(
        "/api/providers/stripe/webhooks/endpoint",
        json={"url": URL, "secret": SECRET, "retry_schedule_seconds": []},
    )
    response = provider.post(
        "/stripe/v1/payment_intents",
        headers=AUTH,
        data={
            "amount": "1500",
            "currency": "eur",
            "payment_method": "pm_card_chargeDeclined",
            "confirm": "true",
            "metadata[plab_verify]": "PLAB-VERIFY-delivery",
        },
    )
    assert response.status_code == 402
    assert provider.app.state.runtime.stripe_webhooks.drain(30)
    listed = management.get("/api/providers/stripe/webhooks/deliveries").json()
    assert [item["type"] for item in listed] == [
        "payment_intent.created", "charge.failed", "payment_intent.payment_failed"
    ]
    return listed


def test_the_api_accepts_the_lab_signature_and_refuses_a_wrong_one(clients):
    provider, management = clients
    listed = deliver_declined_payment(provider, management)
    for item in listed:
        # Past the signature check: neither 401 (stripe_signature_invalid) nor 400.
        assert item["attempt_count"] == 1 and item["last_status_code"] not in {400, 401}, item

    management.put(
        "/api/providers/stripe/webhooks/endpoint",
        json={"url": URL, "secret": "whsec_provider_lab_wrong"},
    )
    refused = management.post(
        f"/api/providers/stripe/webhooks/deliveries/{listed[0]['event_id']}/resend"
    ).json()
    assert refused["attempts"][-1]["status_code"] == 401
    assert "stripe_signature_invalid" in refused["attempts"][-1]["response_excerpt"]


@pytest.mark.xfail(
    strict=False,
    reason=(
        "api main 8acf89b88: core/middleware/envelope_hook.py wraps the flat PaymentWebhookAck "
        "of /v1/webhooks/stripe in {'data': ...}, the response validation of api#3097 refuses "
        "it and the API answers 500 after processing the event (_RAW_SUCCESS_PATHS lists only "
        "Channex and CiaoBooking)"
    ),
)
def test_the_api_acknowledges_the_events_with_2xx(clients):
    provider, management = clients
    listed = deliver_declined_payment(provider, management)
    for item in listed:
        assert (item["status"], item["last_status_code"]) == ("delivered", 200), item
    handled = management.get(
        f"/api/providers/stripe/webhooks/deliveries/{listed[2]['event_id']}"
    ).json()
    assert '"ok"' in handled["attempts"][-1]["response_excerpt"]
