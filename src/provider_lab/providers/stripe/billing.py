"""Stripe resources the Lab builds whole, defaults included (STA-66, same rule as STA-54).

Each builder returns the resource as Stripe test mode answers it with API version
``2026-02-25.clover`` (observed on 2026-12-24): every field present, defaults included, not only
the fields the API reads. The values that depend on the Stripe account (name, country, PDF page
size) are the Lab's synthetic account.
"""

import hashlib
import math
from datetime import UTC, datetime, timedelta
from typing import Any

#: The Lab's synthetic Stripe account, as ``account_*`` fields of an invoice show it.
ACCOUNT_NAME = "Provider Lab"
ACCOUNT_COUNTRY = "IT"

#: Card processing fee Stripe test mode charged on ``pm_card_visa`` (EUR account): 3.15% + €0.25
#: (12000 → 403, observed on 2026-12-24). Other cards and currencies are not modelled.
FEE_PERCENT_BASIS_POINTS = 315
FEE_FIXED = 25
#: Funds of a card charge become available at midnight UTC seven days after the charge.
AVAILABLE_AFTER_DAYS = 7

INVOICE_STATUSES = ("draft", "open", "paid", "void")


def card_fee(amount: int) -> int:
    """Stripe's fee on a card charge, rounded half up to the cent."""
    return math.floor(amount * FEE_PERCENT_BASIS_POINTS / 10000 + 0.5) + FEE_FIXED


def balance_transaction(
    transaction_id: str, *, amount: int, currency: str, source: str, created: int
) -> dict[str, Any]:
    """The ``balance_transaction`` of a captured card charge (``type: charge``)."""
    fee = card_fee(amount)
    day = datetime.fromtimestamp(created, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    available_on = int((day + timedelta(days=AVAILABLE_AFTER_DAYS)).timestamp())
    return {
        "id": transaction_id,
        "object": "balance_transaction",
        "amount": amount,
        "available_on": available_on,
        "balance_type": "payments",
        "created": created,
        "currency": currency,
        "description": None,
        "exchange_rate": None,
        "fee": fee,
        "fee_details": [
            {
                "amount": fee,
                "application": None,
                "currency": currency,
                "description": "Stripe processing fees",
                "type": "stripe_fee",
            }
        ],
        "net": amount - fee,
        "reporting_category": "charge",
        "source": source,
        "status": "pending",
        "type": "charge",
    }


def refund_balance_transaction(
    transaction_id: str, *, amount: int, currency: str, source: str, created: int
) -> dict[str, Any]:
    """The ``balance_transaction`` of a card refund (``type: refund``): the refunded amount
    leaves the balance and Stripe keeps its processing fee (no fee on the refund itself);
    pending until the same day as a charge (observed on test mode, 2026-12-25)."""
    day = datetime.fromtimestamp(created, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "id": transaction_id,
        "object": "balance_transaction",
        "amount": -amount,
        "available_on": int((day + timedelta(days=AVAILABLE_AFTER_DAYS)).timestamp()),
        "balance_type": "payments",
        "created": created,
        "currency": currency,
        "description": "REFUND FOR CHARGE",
        "exchange_rate": None,
        "fee": 0,
        "fee_details": [],
        "net": -amount,
        "reporting_category": "refund",
        "source": source,
        "status": "pending",
        "type": "refund",
    }


def invoice_number_prefix(customer_id: str) -> str:
    """Stripe numbers invoices ``<8 hex>-<sequence>``, the prefix being fixed per customer."""
    return hashlib.sha256(customer_id.encode("utf-8")).hexdigest()[:8].upper()


def invoice_line(
    line_id: str,
    *,
    invoice_id: str,
    invoice_item_id: str,
    price_id: str,
    product_id: str,
    amount: int,
    currency: str,
    description: str | None,
    metadata: dict[str, str],
    created: int,
) -> dict[str, Any]:
    """A one-off invoice item line, as ``InvoiceItem.create`` + ``Invoice.create`` produce it."""
    return {
        "id": line_id,
        "object": "line_item",
        "amount": amount,
        "currency": currency,
        "description": description,
        "discount_amounts": [],
        "discountable": True,
        "discounts": [],
        "invoice": invoice_id,
        "livemode": False,
        "metadata": metadata,
        "parent": {
            "invoice_item_details": {
                "invoice_item": invoice_item_id,
                "proration": False,
                "proration_details": {"credited_items": None},
                "subscription": None,
            },
            "license_fee_subscription_details": None,
            "subscription_item_details": None,
            "type": "invoice_item_details",
        },
        "period": {"end": created, "start": created},
        "pretax_credit_amounts": [],
        "pricing": {
            "price_details": {"price": price_id, "product": product_id},
            "type": "price_details",
            "unit_amount_decimal": str(amount),
        },
        "quantity": 1,
        "quantity_decimal": "1",
        "subtotal": amount,
        "taxes": [],
    }


def invoice(
    invoice_id: str,
    *,
    customer: dict[str, Any],
    status: str,
    number: str | None,
    line: dict[str, Any],
    description: str | None,
    metadata: dict[str, str],
    created: int,
    finalized_at: int | None,
    status_at: int | None,
    hosted_invoice_url: str | None,
    invoice_pdf: str | None,
) -> dict[str, Any]:
    """A one-line invoice in ``draft``, ``open``, ``paid`` (out of band) or ``void``.

    ``status_at`` is when it was paid or voided. ``collection_method`` is
    ``charge_automatically`` with ``auto_advance: false``, so Stripe never attempts payment.
    """
    amount = line["amount"]
    currency = line["currency"]
    paid = status == "paid"
    finalized = status != "draft"
    return {
        "id": invoice_id,
        "object": "invoice",
        "account_country": ACCOUNT_COUNTRY,
        "account_name": ACCOUNT_NAME,
        "account_tax_ids": None,
        "amount_due": amount,
        "amount_overpaid": 0,
        "amount_paid": amount if paid else 0,
        "amount_remaining": 0 if paid else amount,
        "amount_shipping": 0,
        "application": None,
        "attempt_count": 0,
        "attempted": paid,
        "auto_advance": False,
        "automatic_tax": {
            "disabled_reason": None,
            "enabled": False,
            "liability": None,
            "provider": None,
            "status": None,
        },
        "automatically_finalizes_at": None,
        "billing_reason": "manual",
        "collection_method": "charge_automatically",
        "created": created,
        "currency": currency,
        "custom_fields": None,
        "customer": customer["id"],
        "customer_account": None,
        "customer_address": None,
        "customer_email": customer.get("email"),
        "customer_name": customer.get("name"),
        "customer_phone": None,
        "customer_shipping": None,
        "customer_tax_exempt": "none",
        "customer_tax_ids": [],
        "default_payment_method": None,
        "default_source": None,
        "default_tax_rates": [],
        "description": description,
        "discounts": [],
        "due_date": None,
        "effective_at": finalized_at,
        "ending_balance": 0 if finalized else None,
        "footer": None,
        "from_invoice": None,
        "hosted_invoice_url": hosted_invoice_url,
        "invoice_pdf": invoice_pdf,
        "issuer": {"type": "self"},
        "last_finalization_error": None,
        "latest_revision": None,
        "lines": {
            "object": "list",
            "data": [line],
            "has_more": False,
            "total_count": 1,
            "url": f"/v1/invoices/{invoice_id}/lines",
        },
        "livemode": False,
        "metadata": metadata,
        "next_payment_attempt": None,
        "number": number,
        "on_behalf_of": None,
        "parent": None,
        "payment_settings": {
            "default_mandate": None,
            "payment_method_options": None,
            "payment_method_types": None,
        },
        "period_end": created,
        "period_start": created,
        "post_payment_credit_notes_amount": 0,
        "pre_payment_credit_notes_amount": 0,
        "receipt_number": None,
        "rendering": {
            "amount_tax_display": None,
            "pdf": {"page_size": "letter" if finalized else "auto"},
            "template": None,
            "template_version": None,
        },
        "shipping_cost": None,
        "shipping_details": None,
        "starting_balance": 0,
        "statement_descriptor": None,
        "status": status,
        "status_transitions": {
            "finalized_at": finalized_at,
            "marked_uncollectible_at": None,
            "paid_at": status_at if paid else None,
            "voided_at": status_at if status == "void" else None,
        },
        "subtotal": amount,
        "subtotal_excluding_tax": amount,
        "test_clock": None,
        "total": amount,
        "total_discount_amounts": [],
        "total_excluding_tax": amount,
        "total_pretax_credit_amounts": [],
        "total_taxes": [],
        "webhooks_delivered_at": created,
    }


def portal_session(
    session_id: str,
    *,
    configuration: str,
    customer: str,
    created: int,
    locale: str | None,
    on_behalf_of: str | None,
    return_url: str | None,
    url: str,
) -> dict[str, Any]:
    """A ``billing_portal.session`` without ``flow_data`` (the hosted portal's home page)."""
    return {
        "id": session_id,
        "object": "billing_portal.session",
        "after_expiration": None,
        "configuration": configuration,
        "created": created,
        "customer": customer,
        "customer_account": None,
        "flow": None,
        "livemode": False,
        "locale": locale,
        "on_behalf_of": on_behalf_of,
        "return_url": return_url,
        "url": url,
    }


def page(items: list[dict[str, Any]], *, limit: int, starting_after: str | None,
         ending_before: str | None, url: str) -> dict[str, Any]:
    """A Stripe list page over ``items`` (newest first), cursor by object id."""
    ids = [item["id"] for item in items]
    if starting_after in ids:
        items = items[ids.index(starting_after) + 1:]
        has_more = len(items) > limit
        items = items[:limit]
    elif ending_before in ids:
        items = items[: ids.index(ending_before)]
        has_more = len(items) > limit
        items = items[-limit:]
    else:
        has_more = len(items) > limit
        items = items[:limit]
    return {"object": "list", "data": items, "has_more": has_more, "url": url}
