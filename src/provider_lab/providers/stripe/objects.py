"""Whole Stripe objects as test mode renders them with API version ``2026-02-25.clover``.

PaymentIntent, Charge, Refund and PaymentMethod carry every field Stripe returns, defaults
included, because webhook events deliver the whole object in ``data.object`` (STA-70). The
field sets and defaults were read from test-mode events and responses of synthetic
``PLAB-VERIFY-`` payments on 2026-12-23/25 (``scripts/verify_live.py`` compares them).

Cards are the test tokens' cards: ``pm_card_visa`` (4242) and ``pm_card_chargeDeclined`` (0002,
declined with ``generic_decline``); any other ``pm_card_*`` token is a Visa 4242.
"""

import hashlib
from typing import Any

#: Seven days: the authorisation window of a manual-capture card charge (``capture_before``).
CAPTURE_WINDOW = 7 * 86400

#: Test tokens: brand, last4, fingerprint seed, whether the issuer declines.
CARDS = {
    "pm_card_visa": ("visa", "4242", False),
    "pm_card_chargeDeclined": ("visa", "0002", True),
}
DEFAULT_CARD = CARDS["pm_card_visa"]

DECLINE_MESSAGE = "Your card was declined."
DECLINE_DOC_URL = "https://stripe.com/docs/error-codes/card-declined"


def card_of(token: str) -> tuple[str, str, bool]:
    return CARDS.get(token, DEFAULT_CARD)


def _digits(seed: str, length: int) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return str(int(digest, 16))[:length]


def fingerprint(last4: str) -> str:
    """Stable per card number, like Stripe's (16 base62-ish characters)."""
    return hashlib.sha256(f"plab-card-{last4}".encode()).hexdigest()[:16]


def _address() -> dict[str, Any]:
    return {
        "city": None,
        "country": None,
        "line1": None,
        "line2": None,
        "postal_code": None,
        "state": None,
    }


def billing_details() -> dict[str, Any]:
    return {"address": _address(), "email": None, "name": None, "phone": None, "tax_id": None}


def payment_method(
    pm_id: str, *, token: str, created: int, customer: str | None = None
) -> dict[str, Any]:
    brand, last4, _ = card_of(token)
    return {
        "id": pm_id,
        "object": "payment_method",
        "allow_redisplay": "unspecified",
        "billing_details": billing_details(),
        "card": {
            "brand": brand,
            "checks": {
                "address_line1_check": None,
                "address_postal_code_check": None,
                "cvc_check": "pass",
            },
            "country": "US",
            "display_brand": brand,
            "exp_month": 12,
            "exp_year": 2027,
            "fingerprint": fingerprint(last4),
            "funding": "credit",
            "generated_from": None,
            "last4": last4,
            "networks": {"available": [brand], "preferred": None},
            "regulated_status": "unregulated",
            "three_d_secure_usage": {"supported": True},
            "wallet": None,
        },
        "created": created,
        "customer": customer,
        "customer_account": None,
        "livemode": False,
        "metadata": {},
        "shared_payment_granted_token": None,
        "type": "card",
    }


def payment_intent(
    intent_id: str,
    *,
    amount: int,
    currency: str,
    capture_method: str,
    created: int,
    customer: str | None,
    metadata: dict[str, Any],
    payment_method_types: list[str],
    description: str | None = None,
) -> dict[str, Any]:
    """A new PaymentIntent, before confirmation (``requires_payment_method``)."""
    return {
        "id": intent_id,
        "object": "payment_intent",
        "allowed_payment_method_types": None,
        "amount": amount,
        "amount_capturable": 0,
        "amount_details": {"tip": {}},
        "amount_received": 0,
        "application": None,
        "application_fee_amount": None,
        "automatic_payment_methods": None,
        "canceled_at": None,
        "cancellation_reason": None,
        "capture_method": capture_method,
        "client_secret": f"{intent_id}_secret_synthetic",
        "confirmation_method": "automatic",
        "created": created,
        "currency": currency,
        "customer": customer,
        "customer_account": None,
        "description": description,
        "excluded_payment_method_types": None,
        "last_payment_error": None,
        "latest_charge": None,
        "livemode": False,
        "managed_payments": {"enabled": False},
        "metadata": metadata,
        "next_action": None,
        "on_behalf_of": None,
        "payment_method": None,
        "payment_method_configuration_details": None,
        "payment_method_options": {
            "card": {
                "installments": None,
                "mandate_options": None,
                "network": None,
                "request_three_d_secure": "automatic",
            }
        },
        "payment_method_types": payment_method_types,
        "payment_record": None,
        "processing": None,
        "receipt_email": None,
        "review": None,
        "setup_future_usage": None,
        "shared_payment_granted_token": None,
        "shipping": None,
        "source": None,
        "statement_descriptor": None,
        "statement_descriptor_suffix": None,
        "status": "requires_payment_method",
        "transfer_data": None,
        "transfer_group": None,
    }


def charge(
    charge_id: str,
    *,
    intent: dict[str, Any],
    payment_method_id: str,
    token: str,
    created: int,
    receipt_url: str,
) -> dict[str, Any]:
    """The card charge of a confirmed PaymentIntent: authorised, or declined by the issuer."""
    brand, last4, declined = card_of(token)
    amount = intent["amount"]
    manual = intent["capture_method"] == "manual"
    card: dict[str, Any] = {
        "amount_authorized": None if declined else amount,
        "authorization_code": _digits(f"auth-{charge_id}", 6),
        "brand": brand,
        "capture_before": created + CAPTURE_WINDOW,
        "checks": {
            "address_line1_check": None,
            "address_postal_code_check": None,
            "cvc_check": "pass",
        },
        "country": "US",
        "electronic_commerce_indicator": "07",
        "exp_month": 12,
        "exp_year": 2027,
        "extended_authorization": {"status": "disabled"},
        "fingerprint": fingerprint(last4),
        "funding": "credit",
        "incremental_authorization": {"status": "unavailable"},
        "installments": None,
        "last4": last4,
        "mandate": None,
        "multicapture": {"status": "unavailable"},
        "network": brand,
        "network_token": {"used": False},
        "network_transaction_id": _digits(f"ntid-{charge_id}", 15),
        "overcapture": {"maximum_amount_capturable": amount, "status": "unavailable"},
        "regulated_status": "unregulated",
        "three_d_secure": None,
        "transaction_link_id": None,
        "wallet": None,
    }
    if not manual or declined:
        del card["capture_before"]
    if declined:
        outcome = {
            "advice_code": "try_again_later",
            "network_advice_code": None,
            "network_decline_code": "01",
            "network_status": "declined_by_network",
            "reason": "generic_decline",
            "risk_level": "normal",
            "risk_score": 58,
            "seller_message": "The bank did not return any further details with this decline.",
            "type": "issuer_declined",
        }
    else:
        outcome = {
            "advice_code": None,
            "network_advice_code": None,
            "network_decline_code": None,
            "network_status": "approved_by_network",
            "reason": None,
            "risk_level": "normal",
            "risk_score": 13,
            "seller_message": "Payment complete.",
            "type": "authorized",
        }
    return {
        "id": charge_id,
        "object": "charge",
        "amount": amount,
        "amount_captured": 0,
        "amount_refunded": 0,
        "application": None,
        "application_fee": None,
        "application_fee_amount": None,
        "balance_transaction": None,
        "billing_details": billing_details(),
        "calculated_statement_descriptor": "PROVIDER LAB",
        "captured": False,
        "created": created,
        "currency": intent["currency"],
        "customer": intent["customer"],
        "description": intent["description"],
        "destination": None,
        "dispute": None,
        "disputed": False,
        "failure_balance_transaction": None,
        "failure_code": "card_declined" if declined else None,
        "failure_message": DECLINE_MESSAGE if declined else None,
        "fraud_details": {},
        "livemode": False,
        "metadata": dict(intent["metadata"]),
        "on_behalf_of": None,
        "order": None,
        "outcome": outcome,
        "paid": not declined,
        "payment_intent": intent["id"],
        "payment_method": payment_method_id,
        "payment_method_details": {"card": card, "type": "card"},
        "radar_options": {},
        "receipt_email": None,
        "receipt_number": None,
        "receipt_url": None if declined else receipt_url,
        "refunded": False,
        "review": None,
        "shipping": None,
        "source": None,
        "source_transfer": None,
        "statement_descriptor": None,
        "statement_descriptor_suffix": None,
        "status": "failed" if declined else "succeeded",
        "transfer_data": None,
        "transfer_group": None,
    }


def decline_error(charge_id: str, method: dict[str, Any]) -> dict[str, Any]:
    """``last_payment_error`` of a declined card (the 402 error adds the intent and the log URL)."""
    return {
        "advice_code": "try_again_later",
        "charge": charge_id,
        "code": "card_declined",
        "decline_code": "generic_decline",
        "doc_url": DECLINE_DOC_URL,
        "message": DECLINE_MESSAGE,
        "network_decline_code": "01",
        "payment_method": method,
        "payment_method_type": "card",
        "type": "card_error",
    }


def refund(
    refund_id: str,
    *,
    amount: int,
    charge_record: dict[str, Any],
    balance_transaction: str,
    created: int,
    metadata: dict[str, Any],
    reason: str | None,
) -> dict[str, Any]:
    """A card refund as ``Refund.create`` answers it: the acquirer reference is still pending."""
    return {
        "id": refund_id,
        "object": "refund",
        "amount": amount,
        "application": None,
        "balance_transaction": balance_transaction,
        "charge": charge_record["id"],
        "created": created,
        "currency": charge_record["currency"],
        "customer": charge_record["customer"],
        "customer_account": None,
        "destination_details": {
            "card": {
                "reference_status": "pending",
                "reference_type": "acquirer_reference_number",
                "type": "refund",
            },
            "type": "card",
        },
        "metadata": metadata,
        "payment_intent": charge_record["payment_intent"],
        "payment_method": charge_record["payment_method"],
        "reason": reason,
        "receipt_number": None,
        "source_transfer_reversal": None,
        "status": "succeeded",
        "transfer_reversal": None,
    }


def refund_reference(refund_id: str) -> str:
    """The acquirer reference number Stripe adds moments after the refund (``refund.updated``)."""
    return _digits(f"arn-{refund_id}", 16)
