"""Stripe webhook events: sequences as test mode sends them, signature, retries (STA-70)."""

import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from provider_lab.providers.stripe.routes import STRIPE_API_VERSION
from provider_lab.providers.stripe.webhooks import sign

AUTH = {"authorization": "Bearer sk_test_synthetic"}
SECRET = "whsec_provider_lab_test"
HOLD = {
    "amount": "12000",
    "currency": "eur",
    "payment_method": "pm_card_visa",
    "off_session": "true",
    "confirm": "true",
    "capture_method": "manual",
    "payment_method_types[0]": "card",
    "metadata[booking_id]": "booking-001",
}


def verify(payload: bytes, header: str, secret: str, tolerance: int = 300) -> dict:
    """Stripe's documented check (what ``stripe.Webhook.construct_event`` does)."""
    items = dict(part.split("=", 1) for part in header.split(","))
    timestamp = int(items["t"])
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, items["v1"]):
        raise ValueError("signature mismatch")
    if abs(time.time() - timestamp) > tolerance:
        raise ValueError("timestamp outside tolerance")
    return json.loads(payload)


class Receiver:
    """A local webhook endpoint: verifies the signature, answers the queued status codes."""

    def __init__(self, statuses=()):
        self.statuses = list(statuses)
        self.received: list[dict] = []
        self.headers: list[dict] = []
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers["content-length"]))
                try:
                    event = verify(body, self.headers["stripe-signature"], SECRET)
                except (ValueError, KeyError):
                    self.send_response(400)
                    self.end_headers()
                    return
                receiver.received.append(event)
                receiver.headers.append({k.lower(): v for k, v in self.headers.items()})
                status = receiver.statuses.pop(0) if receiver.statuses else 200
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status": "ok"}' if status == 200 else b'{"error": "no"}')

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/webhooks/stripe"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def receiver():
    found = Receiver()
    yield found
    found.close()


def configure(management, url, **extra):
    response = management.put(
        "/api/providers/stripe/webhooks/endpoint",
        json={"url": url, "secret": SECRET, "retry_schedule_seconds": [0.05, 0.05], **extra},
    )
    assert response.status_code == 200, response.text
    return response.json()


def events(management):
    return [
        management.get(f"/api/providers/stripe/webhooks/deliveries/{item['event_id']}").json()[
            "event"
        ]
        for item in management.get("/api/providers/stripe/webhooks/deliveries").json()
    ]


def drain(provider):
    assert provider.app.state.runtime.stripe_webhooks.drain(10)


def test_signature_is_stripes_v1_scheme():
    header = sign(b'{"id": "evt_1"}', "whsec_x", 1700000000)
    digest = hmac.new(b"whsec_x", b'1700000000.{"id": "evt_1"}', hashlib.sha256).hexdigest()
    assert header == f"t=1700000000,v1={digest}"


def test_manual_hold_capture_refund_event_sequence(clients):
    provider, management = clients
    intent = provider.post("/stripe/v1/payment_intents", headers=AUTH, data=HOLD).json()
    provider.post(
        f"/stripe/v1/payment_intents/{intent['id']}/capture",
        headers=AUTH,
        data={"amount_to_capture": "8000"},
    )
    provider.post(
        "/stripe/v1/refunds",
        headers={**AUTH, "idempotency-key": "refund-1"},
        data={"payment_intent": intent["id"], "amount": "3000"},
    )
    sent = events(management)
    assert [item["type"] for item in sent] == [
        "payment_intent.created",
        "charge.succeeded",
        "payment_intent.amount_capturable_updated",
        "charge.captured",
        "payment_intent.succeeded",
        "refund.created",
        "charge.refunded",
        "refund.updated",
        "charge.refund.updated",
    ]
    for item in sent:
        assert item["object"] == "event" and item["id"].startswith("evt_")
        assert (item["api_version"], item["livemode"]) == (STRIPE_API_VERSION, False)
        assert item["pending_webhooks"] == 0  # no endpoint configured
        assert isinstance(item["created"], int)

    created, succeeded, capturable, captured, paid = sent[:5]
    assert created["data"]["object"]["status"] == "requires_payment_method"
    assert created["data"]["object"]["payment_method"] is None
    assert "previous_attributes" not in created["data"]
    assert created["request"]["id"].startswith("req_")
    charge = succeeded["data"]["object"]
    assert (charge["captured"], charge["balance_transaction"]) == (False, None)
    assert charge["payment_intent"] == intent["id"]
    assert charge["metadata"] == {"booking_id": "booking-001"}
    assert "capture_before" in charge["payment_method_details"]["card"]
    assert capturable["data"]["object"]["amount_capturable"] == 12000

    captured_charge = captured["data"]["object"]
    assert (captured_charge["captured"], captured_charge["amount_captured"]) == (True, 8000)
    assert captured_charge["balance_transaction"].startswith("txn_")
    previous = captured["data"]["previous_attributes"]
    assert previous["balance_transaction"] is None and previous["captured"] is False
    assert previous["receipt_url"] != captured_charge["receipt_url"]
    transaction = provider.get(
        f"/stripe/v1/balance_transactions/{captured_charge['balance_transaction']}", headers=AUTH
    ).json()
    assert (transaction["amount"], transaction["fee"], transaction["source"]) == (
        8000, 277, charge["id"]
    )
    assert paid["data"]["object"]["amount_received"] == 8000

    refund_created, refunded, refund_updated, charge_refund_updated = sent[5:]
    assert refund_created["data"]["previous_attributes"] == {}
    assert refund_created["request"]["idempotency_key"] == "refund-1"
    assert refunded["data"]["object"]["amount_refunded"] == 3000
    assert refunded["data"]["object"]["refunded"] is False  # partial
    assert refunded["data"]["previous_attributes"]["amount_refunded"] == 0
    assert refund_updated["request"] == {"id": None, "idempotency_key": None}
    card = refund_updated["data"]["object"]["destination_details"]["card"]
    assert card["reference_status"] == "available" and card["reference"]
    assert refund_updated["data"]["object"] == charge_refund_updated["data"]["object"]
    refund_txn = refund_created["data"]["object"]["balance_transaction"]
    assert provider.get(f"/stripe/v1/balance_transactions/{refund_txn}", headers=AUTH).json()[
        "amount"
    ] == -3000


def test_automatic_async_capture_sends_the_balance_transaction_on_charge_updated(clients):
    """Test mode, ``automatic_async`` (Stripe's default, what the API sends): ``charge.succeeded``
    has no balance transaction yet; ``charge.updated`` brings it (api#4003 reads it there)."""
    provider, management = clients
    data = {key: value for key, value in HOLD.items() if key != "capture_method"}
    intent = provider.post("/stripe/v1/payment_intents", headers=AUTH, data=data).json()
    assert intent["capture_method"] == "automatic_async"
    assert intent["status"] == "succeeded"
    sent = events(management)
    assert [item["type"] for item in sent] == [
        "payment_intent.created",
        "charge.succeeded",
        "payment_intent.succeeded",
        "charge.updated",
    ]
    succeeded, updated = sent[1]["data"]["object"], sent[3]["data"]["object"]
    assert (succeeded["captured"], succeeded["balance_transaction"]) == (True, None)
    assert "capture_before" not in succeeded["payment_method_details"]["card"]
    assert updated["balance_transaction"].startswith("txn_")
    assert sent[3]["data"]["previous_attributes"]["balance_transaction"] is None
    assert sent[3]["request"] == {"id": None, "idempotency_key": None}
    fee = provider.get(
        f"/stripe/v1/balance_transactions/{updated['balance_transaction']}", headers=AUTH
    ).json()["fee"]
    assert fee == 403


def test_automatic_capture_has_the_balance_transaction_on_charge_succeeded(clients):
    provider, management = clients
    provider.post(
        "/stripe/v1/payment_intents", headers=AUTH, data={**HOLD, "capture_method": "automatic"}
    )
    sent = events(management)
    assert [item["type"] for item in sent] == [
        "payment_intent.created", "charge.succeeded", "payment_intent.succeeded"
    ]
    assert sent[1]["data"]["object"]["balance_transaction"].startswith("txn_")


def test_declined_card_is_a_402_and_payment_failed(clients):
    provider, management = clients
    data = {**HOLD, "payment_method": "pm_card_chargeDeclined", "capture_method": "automatic"}
    headers = {**AUTH, "idempotency-key": "declined-1"}
    response = provider.post("/stripe/v1/payment_intents", headers=headers, data=data)
    assert response.status_code == 402
    error = response.json()["error"]
    assert (error["type"], error["code"], error["decline_code"]) == (
        "card_error", "card_declined", "generic_decline"
    )
    assert error["payment_intent"]["status"] == "requires_payment_method"
    assert error["payment_intent"]["last_payment_error"]["message"] == "Your card was declined."
    assert error["payment_method"]["card"]["last4"] == "0002"
    replay = provider.post("/stripe/v1/payment_intents", headers=headers, data=data)
    assert replay.status_code == 402
    assert replay.json()["error"]["payment_intent"]["id"] == error["payment_intent"]["id"]

    sent = events(management)
    assert [item["type"] for item in sent] == [
        "payment_intent.created", "charge.failed", "payment_intent.payment_failed"
    ]
    failed_charge = sent[1]["data"]["object"]
    assert (failed_charge["status"], failed_charge["failure_code"]) == ("failed", "card_declined")
    assert failed_charge["receipt_url"] is None and failed_charge["paid"] is False
    failed = sent[2]["data"]["object"]
    assert failed["last_payment_error"]["code"] == "card_declined"
    assert failed["payment_method"] is None


def test_cancel_sends_payment_intent_canceled(clients):
    provider, management = clients
    intent = provider.post("/stripe/v1/payment_intents", headers=AUTH, data=HOLD).json()
    provider.post(f"/stripe/v1/payment_intents/{intent['id']}/cancel", headers=AUTH)
    sent = events(management)
    assert sent[-1]["type"] == "payment_intent.canceled"
    assert sent[-1]["data"]["object"]["status"] == "canceled"


def test_signed_delivery_retry_and_resend(clients):
    provider, management = clients
    receiver = Receiver(statuses=[500])
    try:
        endpoint = configure(management, receiver.url)
        assert endpoint["secret_configured"] is True and "secret" not in endpoint
        data = {key: value for key, value in HOLD.items() if key != "capture_method"}
        provider.post("/stripe/v1/payment_intents", headers=AUTH, data=data)
        drain(provider)
        time.sleep(0.1)
        drain(provider)
        listed = management.get("/api/providers/stripe/webhooks/deliveries").json()
        assert [item["status"] for item in listed] == ["delivered"] * 4
        assert listed[0]["attempt_count"] == 2  # 500 first, then retried
        # The failed event does not hold back the next ones; its retry comes after them.
        assert [event["type"] for event in receiver.received] == [
            "payment_intent.created",
            "charge.succeeded",
            "payment_intent.succeeded",
            "charge.updated",
            "payment_intent.created",
        ]
        assert receiver.received[0]["id"] == receiver.received[-1]["id"]
        assert receiver.received[0]["pending_webhooks"] == 1
        headers = receiver.headers[0]
        assert headers["user-agent"] == "Stripe/1.0 (+https://stripe.com/docs/webhooks)"
        assert headers["content-type"] == "application/json; charset=utf-8"

        detail = management.get(
            f"/api/providers/stripe/webhooks/deliveries/{listed[0]['event_id']}"
        ).json()
        assert [attempt["status_code"] for attempt in detail["attempts"]] == [500, 200]

        resent = management.post(
            f"/api/providers/stripe/webhooks/deliveries/{listed[3]['event_id']}/resend"
        ).json()
        assert resent["attempts"][-1]["manual"] is True
        assert resent["attempts"][-1]["status_code"] == 200
        assert receiver.received[-1]["id"] == listed[3]["event_id"]

        charge_events = management.get(
            "/api/providers/stripe/webhooks/deliveries", params={"type": "charge.updated"}
        ).json()
        assert len(charge_events) == 1
    finally:
        receiver.close()


def test_exhausted_retries_fail_and_reset_clears(clients):
    provider, management = clients
    receiver = Receiver(statuses=[503, 503, 503])
    try:
        configure(management, receiver.url, enabled_events=["payment_intent.created"])
        provider.post("/stripe/v1/payment_intents", headers=AUTH, data=HOLD)
        for _ in range(5):
            drain(provider)
            time.sleep(0.06)
        listed = management.get("/api/providers/stripe/webhooks/deliveries").json()
        by_type = {item["type"]: item for item in listed}
        assert by_type["payment_intent.created"]["status"] == "failed"
        assert by_type["payment_intent.created"]["attempt_count"] == 3
        assert by_type["charge.succeeded"]["status"] == "skipped"
        assert "enabled_events" in by_type["charge.succeeded"]["skipped_reason"]

        management.post("/api/providers/stripe/reset")
        assert management.get("/api/providers/stripe/webhooks/deliveries").json() == []
        assert management.get("/api/providers/stripe/webhooks/endpoint").json()["url"]
    finally:
        receiver.close()


def test_unreachable_endpoint_and_missing_event(clients, receiver):
    provider, management = clients
    configure(management, "http://127.0.0.1:9/webhooks/stripe", retry_schedule_seconds=[])
    provider.post("/stripe/v1/payment_intents", headers=AUTH, data={"amount": "100"})
    drain(provider)
    [item] = management.get("/api/providers/stripe/webhooks/deliveries").json()
    assert item["status"] == "failed" and item["last_error"].startswith("ConnectError")

    configure(management, receiver.url)
    resent = management.post(f"/api/providers/stripe/webhooks/deliveries/{item['event_id']}/resend")
    assert resent.json()["status"] == "delivered"
    missing = management.post("/api/providers/stripe/webhooks/deliveries/evt_missing/resend")
    assert missing.status_code == 404
    bad = management.put("/api/providers/stripe/webhooks/endpoint", json={"url": "ftp://x"})
    assert bad.status_code == 422
