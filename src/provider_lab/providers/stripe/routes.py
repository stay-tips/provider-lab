import copy
import html
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.providers.stripe import billing, objects, webhooks
from provider_lab.runtime import Runtime

#: The Stripe API version the Lab answers as: the one stripe-python 14.4.0 (the SDK in the API's
#: ``requirements.lock``) sends by default. The API should pin the same ``stripe.api_version``.
STRIPE_API_VERSION = "2026-02-25.clover"


CAPTURABLE = {"requires_capture"}
#: The fields of a card decline's 402 error before ``payment_intent`` (Stripe's order).
DECLINE_FIELDS = (
    "advice_code",
    "charge",
    "code",
    "decline_code",
    "doc_url",
    "message",
    "network_decline_code",
)
CANCELABLE = {
    "requires_payment_method",
    "requires_capture",
    "requires_reauthorization",
    "requires_confirmation",
    "requires_action",
    "expired",
    "processing",
}
MISSING_API_KEY = (
    "You did not provide an API key. You need to provide your API key in the Authorization "
    "header, using Bearer auth (e.g. 'Authorization: Bearer YOUR_SECRET_KEY'). See "
    "https://stripe.com/docs/api#authentication for details, or we can help at "
    "https://support.stripe.com/."
)


def nested(payload: dict[str, Any], name: str) -> dict[str, Any]:
    """``metadata[key]=value`` form fields as a dict (stripe-python's encoding)."""
    prefix = f"{name}["
    return {
        key.removeprefix(prefix).removesuffix("]"): value
        for key, value in payload.items()
        if key.startswith(prefix)
    }


def listed(payload: dict[str, Any], name: str) -> list[Any]:
    """``name[0]=a&name[1]=b`` (or repeated ``name[]``) form fields as a list."""
    values = nested(payload, name)
    if name in payload:
        values = {"": payload[name]}
    flat: list[Any] = []
    for value in values.values():
        flat.extend(value if isinstance(value, list) else [value])
    return flat


def truthy(value: Any) -> bool:
    return str(value).lower() == "true"


def money(amount: int, currency: str) -> str:
    symbol = {"eur": "€", "usd": "$", "gbp": "£"}.get(currency.lower())
    value = f"{amount / 100:,.2f}"
    return f"{symbol}{value}" if symbol else f"{value} {currency.upper()}"


def version_error(requested: str) -> dict[str, Any]:
    return {
        "error": {
            "type": "invalid_request_error",
            "code": "api_version_mismatch",
            "message": (
                f"Provider Lab simulates Stripe API version {STRIPE_API_VERSION}; "
                f"the request asked for {requested}."
            ),
        }
    }


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with one line of text (the Lab's ``invoice_pdf``)."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 14 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    return out


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/stripe/v1", tags=["Stripe"])
    #: Lab-only pages and helpers, outside Stripe's API (``/stripe/lab/...``).
    lab = APIRouter(prefix="/stripe/lab", tags=["Stripe"])

    async def form(request: Request) -> dict[str, Any]:
        parsed = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        return {key: values[-1] if len(values) == 1 else values for key, values in parsed.items()}

    async def execute(
        request: Request,
        operation: str,
        action: Callable[[], Awaitable[tuple[Any, int, Any]]],
    ) -> Response:
        capture = TrafficCapture()
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return await auth_error(
                runtime,
                request,
                capture,
                provider="stripe",
                operation=operation,
                body={"error": {"type": "invalid_request_error", "message": MISSING_API_KEY}},
            )
        requested_version = request.headers.get("stripe-version")
        if requested_version and requested_version != STRIPE_API_VERSION:
            # Real Stripe would honour any valid version; the Lab refuses, so that a drifting
            # SDK or pin in the API fails loudly against a surface modelled on one version.
            response = await record_json(
                runtime,
                request,
                capture,
                provider="stripe",
                operation=operation,
                body=version_error(requested_version),
                status=400,
                request_body=None,
                fault_rule_id=None,
                attempt_number=1,
            )
            response.headers["Stripe-Version"] = STRIPE_API_VERSION
            return response
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="stripe",
            operation=operation,
        )
        if early is not None:
            return early
        body, status, request_body = await action()
        response = await record_json(
            runtime,
            request,
            capture,
            provider="stripe",
            operation=operation,
            body=body,
            status=status,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        response.headers["Stripe-Version"] = STRIPE_API_VERSION
        response.headers["Request-Id"] = request_id(request)
        return response

    def stripe_id(prefix: str) -> str:
        return runtime.state.next_id(prefix).replace("-", "_", 1)

    def request_id(request: Request) -> str:
        """The ``req_`` id of this request: ``Request-Id`` header and ``event.request.id``."""
        if not hasattr(request.state, "stripe_request_id"):
            request.state.stripe_request_id = stripe_id("req")
        return request.state.stripe_request_id

    def idempotency_key(request: Request) -> str:
        """The request's key; Stripe makes one up for a POST sent without (``event.request``)."""
        if not hasattr(request.state, "stripe_idempotency_key"):
            request.state.stripe_idempotency_key = request.headers.get(
                "idempotency-key"
            ) or str(uuid.uuid4())
        return request.state.stripe_idempotency_key

    def emit(
        request: Request | None,
        event_type: str,
        data_object: dict[str, Any],
        previous_attributes: dict[str, Any] | None = None,
    ) -> None:
        """Record a webhook event and queue its delivery. ``request`` is ``None`` for the
        updates Stripe makes on its own moments later (``charge.updated``, ``refund.updated``)."""
        runtime.stripe_webhooks.publish(
            webhooks.event(
                event_type,
                data_object,
                created=now(),
                api_version=STRIPE_API_VERSION,
                request_id=request_id(request) if request else None,
                idempotency_key=idempotency_key(request) if request else None,
                previous_attributes=previous_attributes,
            )
        )

    def unexpected_state(message: str) -> dict[str, Any]:
        return {
            "error": {
                "type": "invalid_request_error",
                "code": "payment_intent_unexpected_state",
                "message": message,
            }
        }

    def order(status: str) -> int:
        """The status order of Stripe's ``cancel`` refusal message."""
        return [
            "requires_payment_method",
            "requires_capture",
            "requires_reauthorization",
            "requires_confirmation",
            "requires_action",
            "expired",
            "processing",
        ].index(status)

    async def create_idempotent(
        request: Request,
        *,
        operation: str,
        resource: str,
        prefix: str,
        build: Callable[[str, dict[str, Any]], dict[str, Any]],
        validate: Callable[[dict[str, Any]], tuple[dict[str, Any], int] | None] | None = None,
        respond: Callable[[dict[str, Any]], tuple[dict[str, Any], int]] | None = None,
        after: Callable[[dict[str, Any]], None] | None = None,
    ) -> Response:
        """``respond`` turns the stored object into the answer (a declined card is a 402, also
        on an idempotent replay); ``after`` runs once the answer is taken (later updates)."""

        def answer(stored: dict[str, Any]) -> tuple[dict[str, Any], int]:
            return respond(stored) if respond else (stored, 200)

        async def action() -> tuple[Any, int, Any]:
            payload = await form(request)
            idempotency_key = request.headers.get("idempotency-key")
            async with runtime.state.lock:
                resources = runtime.state.resources["stripe"]
                cache_key = f"{operation}:{idempotency_key}" if idempotency_key else None
                if cache_key and cache_key in resources["idempotency"]:
                    existing_id = resources["idempotency"][cache_key]
                    return *answer(copy.deepcopy(resources[resource][existing_id])), payload
                refused = validate(payload) if validate else None
                if refused is not None:
                    return refused[0], refused[1], payload
                resource_id = stripe_id(prefix)
                created = build(resource_id, payload)
                resources[resource][resource_id] = created
                if cache_key:
                    resources["idempotency"][cache_key] = resource_id
                body, status = answer(copy.deepcopy(created))
                if after:
                    after(created)
            return body, status, payload

        return await execute(request, operation, action)

    def payment_method(value: Any, created: int, customer: str | None = None) -> str | None:
        """A test token such as ``pm_card_visa`` becomes a new PaymentMethod, like in Stripe."""
        if not value:
            return None
        if str(value).startswith("pm_card_"):
            method_id = stripe_id("pm")
            runtime.state.resources["stripe"]["payment_methods"][method_id] = {
                "token": str(value),
                "object": objects.payment_method(
                    method_id, token=str(value), created=created, customer=customer
                ),
            }
            return method_id
        return str(value)

    def method_token(method_id: str) -> str:
        """The test token a Lab PaymentMethod was made from (``pm_card_visa`` otherwise)."""
        found = runtime.state.resources["stripe"]["payment_methods"].get(method_id)
        return found["token"] if found else "pm_card_visa"

    def method_object(method_id: str, created: int) -> dict[str, Any]:
        found = runtime.state.resources["stripe"]["payment_methods"].get(method_id)
        if found:
            return copy.deepcopy(found["object"])
        return objects.payment_method(method_id, token="pm_card_visa", created=created)

    @router.post("/customers")
    async def create_customer(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": resource_id,
                "object": "customer",
                "email": payload.get("email"),
                "name": payload.get("name"),
                "metadata": nested(payload, "metadata"),
            }

        return await create_idempotent(
            request,
            operation="create_customer",
            resource="customers",
            prefix="cus",
            build=build,
        )

    @router.post("/setup_intents")
    async def create_setup_intent(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            method = payment_method(payload.get("payment_method"), now(), payload.get("customer"))
            if method is None:
                status = "requires_payment_method"
            else:
                status = "succeeded" if truthy(payload.get("confirm")) else "requires_confirmation"
            return {
                "id": resource_id,
                "object": "setup_intent",
                "cancellation_reason": None,
                "client_secret": f"{resource_id}_secret_synthetic",
                "customer": payload.get("customer"),
                "livemode": False,
                "metadata": nested(payload, "metadata"),
                "payment_method": method,
                "payment_method_types": listed(payload, "payment_method_types") or ["card"],
                "status": status,
                "usage": payload.get("usage", "off_session"),
            }

        return await create_idempotent(
            request,
            operation="create_setup_intent",
            resource="setup_intents",
            prefix="seti",
            build=build,
        )

    def now() -> int:
        return int(runtime.state.clock.now().timestamp())

    def charges() -> dict[str, dict[str, Any]]:
        return runtime.state.resources["stripe"]["charges"]

    def receipt_url(request: Request, charge_id: str, version: int) -> str:
        return f"{lab_base(request)}/receipts/{charge_id}/{version}"

    def new_receipt(request: Request, charge: dict[str, Any]) -> str | None:
        """Stripe issues a new ``receipt_url`` at every change of a paid charge; answers the old
        one (``previous_attributes``)."""
        old = charge["receipt_url"]
        version = int(old.rsplit("/", 1)[1]) + 1 if old else 1
        charge["receipt_url"] = receipt_url(request, charge["id"], version)
        return old

    def capture_charge(request: Request, charge: dict[str, Any], amount: int) -> dict[str, Any]:
        """Capturing a charge creates its balance transaction, on the captured amount; answers
        the previous values of what changed."""
        previous = {
            "amount_captured": charge["amount_captured"],
            "balance_transaction": charge["balance_transaction"],
            "captured": charge["captured"],
        }
        transaction_id = stripe_id("txn")
        runtime.state.resources["stripe"]["balance_transactions"][transaction_id] = (
            billing.balance_transaction(
                transaction_id,
                amount=amount,
                currency=charge["currency"],
                source=charge["id"],
                created=now(),
            )
        )
        charge.update(captured=True, amount_captured=amount, balance_transaction=transaction_id)
        previous["receipt_url"] = new_receipt(request, charge)
        return previous

    @router.post("/payment_intents")
    async def create_payment_intent(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            """Off-session ``confirm=true`` with a card: authorised at once (test cards), or
            declined for ``pm_card_chargeDeclined``.

            Events, as test mode sends them: ``payment_intent.created``, then for a manual
            capture ``charge.succeeded`` (uncaptured) and ``payment_intent.amount_capturable_
            updated``; for ``automatic_async`` (the default) ``charge.succeeded`` (captured, no
            balance transaction yet), ``payment_intent.succeeded`` and ``charge.updated`` with
            the ``balance_transaction``; for ``automatic`` ``charge.succeeded`` already with the
            balance transaction and ``payment_intent.succeeded`` (no ``charge.updated``); for a
            decline ``charge.failed`` and ``payment_intent.payment_failed``.
            """
            created = now()
            customer = payload.get("customer")
            token = str(payload.get("payment_method") or "")
            method = payment_method(payload.get("payment_method"), created, customer)
            intent = objects.payment_intent(
                resource_id,
                amount=int(payload.get("amount", 0)),
                currency=payload.get("currency", "eur"),
                capture_method=payload.get("capture_method", "automatic_async"),
                created=created,
                customer=customer,
                metadata=nested(payload, "metadata"),
                payment_method_types=listed(payload, "payment_method_types") or ["card"],
                description=payload.get("description"),
            )
            emit(request, "payment_intent.created", intent)
            if method is None:
                return intent
            intent["payment_method"] = method
            if not truthy(payload.get("confirm")):
                intent["status"] = "requires_confirmation"
                return intent
            if not token.startswith("pm_card_"):
                token = method_token(method)
            charge_id = stripe_id("ch")
            charge = objects.charge(
                charge_id,
                intent=intent,
                payment_method_id=method,
                token=token,
                created=created,
                receipt_url=receipt_url(request, charge_id, 1),
            )
            charges()[charge_id] = charge
            intent["latest_charge"] = charge_id
            if charge["status"] == "failed":
                intent["payment_method"] = None
                intent["last_payment_error"] = objects.decline_error(
                    charge_id, method_object(method, created)
                )
                emit(request, "charge.failed", charge)
                emit(request, "payment_intent.payment_failed", intent)
                return intent
            if intent["capture_method"] == "manual":
                intent["status"] = "requires_capture"
                intent["amount_capturable"] = intent["amount"]
                emit(request, "charge.succeeded", charge)
                emit(request, "payment_intent.amount_capturable_updated", intent)
                return intent
            intent["status"] = "succeeded"
            intent["amount_received"] = intent["amount"]
            if intent["capture_method"] == "automatic":
                capture_charge(request, charge, intent["amount"])
                emit(request, "charge.succeeded", charge)
                emit(request, "payment_intent.succeeded", intent)
                return intent
            # automatic_async (Stripe's default): the balance transaction comes moments later.
            charge.update(captured=True, amount_captured=intent["amount"])
            emit(request, "charge.succeeded", charge)
            emit(request, "payment_intent.succeeded", intent)
            previous = capture_charge(request, charge, intent["amount"])
            emit(
                None,
                "charge.updated",
                charge,
                {
                    "balance_transaction": previous["balance_transaction"],
                    "receipt_url": previous["receipt_url"],
                },
            )
            return intent

        def respond(intent: dict[str, Any]) -> tuple[dict[str, Any], int]:
            """A declined card: HTTP 402 ``card_error`` carrying the intent (``CardError``)."""
            error = intent.get("last_payment_error")
            if not error:
                return intent, 200
            body = {key: error[key] for key in DECLINE_FIELDS}
            body["payment_intent"] = intent
            body["payment_method"] = error["payment_method"]
            body["request_log_url"] = f"{lab_base(request)}/logs/{request_id(request)}"
            body["type"] = error["type"]
            return {"error": body}, 402

        return await create_idempotent(
            request,
            operation="create_payment_intent",
            resource="payment_intents",
            prefix="pi",
            build=build,
            respond=respond,
        )

    async def payment_intent_action(
        request: Request,
        intent_id: str,
        operation: str,
        mutate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await form(request) if request.method == "POST" else {}
            async with runtime.state.lock:
                intent = runtime.state.resources["stripe"]["payment_intents"].get(intent_id)
                if intent is None:
                    return (
                        {
                            "error": {
                                "type": "invalid_request_error",
                                "code": "resource_missing",
                                "message": f"No such payment_intent: '{intent_id}'",
                                "param": "intent",
                            }
                        },
                        404,
                        payload,
                    )
                if mutate and (refused := mutate(intent, payload)) is not None:
                    return refused, 400, payload
                result = copy.deepcopy(intent)
            return result, 200, payload

        return await execute(request, operation, action)

    @router.get("/payment_intents/{intent_id}")
    async def retrieve_payment_intent(intent_id: str, request: Request) -> Response:
        return await payment_intent_action(request, intent_id, "retrieve_payment_intent")

    @router.post("/payment_intents/{intent_id}/capture")
    async def capture_payment_intent(intent_id: str, request: Request) -> Response:
        def capture(intent: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
            """Events: ``charge.captured`` (with the ``balance_transaction``; test mode sends no
            ``charge.updated`` here), then ``payment_intent.succeeded``."""
            if intent["status"] not in CAPTURABLE:
                return unexpected_state(
                    "This PaymentIntent could not be captured because it has a status of "
                    f"{intent['status']}. Only a PaymentIntent with one of the following "
                    "statuses may be captured: requires_capture."
                )
            amount = int(payload.get("amount_to_capture", intent["amount_capturable"]))
            intent["amount_received"] = amount
            intent["amount_capturable"] = 0
            intent["status"] = "succeeded"
            charge = charges().get(intent.get("latest_charge") or "")
            if charge is not None and not charge["captured"]:
                previous = capture_charge(request, charge, amount)
                emit(request, "charge.captured", charge, previous)
            emit(request, "payment_intent.succeeded", intent)
            return None

        return await payment_intent_action(request, intent_id, "capture_payment_intent", capture)

    @router.post("/payment_intents/{intent_id}/cancel")
    async def cancel_payment_intent(intent_id: str, request: Request) -> Response:
        def cancel(intent: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
            if intent["status"] not in CANCELABLE:
                return unexpected_state(
                    "You cannot cancel this PaymentIntent because it has a status of "
                    f"{intent['status']}. Only a PaymentIntent with one of the following "
                    f"statuses may be canceled: {', '.join(sorted(CANCELABLE, key=order))}."
                )
            intent["status"] = "canceled"
            intent["canceled_at"] = int(runtime.state.clock.now().timestamp())
            intent["cancellation_reason"] = payload.get("cancellation_reason")
            intent["amount_capturable"] = 0
            emit(request, "payment_intent.canceled", intent)
            return None

        return await payment_intent_action(request, intent_id, "cancel_payment_intent", cancel)

    @router.post("/transfers")
    async def create_transfer(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": resource_id,
                "object": "transfer",
                "amount": int(payload.get("amount", 0)),
                "currency": payload.get("currency", "eur"),
                "destination": payload.get("destination"),
                "description": payload.get("description"),
                "reversed": False,
            }

        return await create_idempotent(
            request,
            operation="create_transfer",
            resource="transfers",
            prefix="tr",
            build=build,
        )

    def invalid_request(
        code: str | None, message: str, param: str | None = None
    ) -> dict[str, Any]:
        """Stripe omits ``code`` on some refusals (refund amount, missing parameter)."""
        error: dict[str, Any] = {"type": "invalid_request_error", "message": message}
        if code:
            error["code"] = code
        if param:
            error["param"] = param
        return {"error": error}

    @router.post("/refunds")
    async def create_refund(request: Request) -> Response:
        """``Refund.create`` on a PaymentIntent: full or partial, never above what was received.

        Events: ``refund.created`` and ``charge.refunded``, then (Stripe's own update, moments
        later, when the acquirer reference arrives) ``refund.updated`` and
        ``charge.refund.updated``.
        """

        def charge_of(intent: dict[str, Any]) -> dict[str, Any] | None:
            return charges().get(intent.get("latest_charge") or "")

        def unrefunded(intent: dict[str, Any]) -> int:
            charge = charge_of(intent)
            return charge["amount_captured"] - charge["amount_refunded"] if charge else 0

        def validate(payload: dict[str, Any]) -> tuple[dict[str, Any], int] | None:
            intent_id = payload.get("payment_intent")
            if not intent_id:
                message = (
                    "One of the following params should be provided for this request: "
                    "payment_intent or charge."
                )
                return invalid_request(None, message), 400
            intent = runtime.state.resources["stripe"]["payment_intents"].get(intent_id)
            if intent is None:
                message = f"No such payment_intent: '{intent_id}'"
                return invalid_request("resource_missing", message, "payment_intent"), 404
            charge = intent.get("latest_charge")
            if intent.get("status") != "succeeded":
                if charge:
                    message = (
                        f"This uncaptured Charge was created by a PaymentIntent ({intent_id}). "
                        "You must cancel the PaymentIntent to reverse the authorization instead "
                        "of refunding the Charge directly. For more information, see "
                        "https://stripe.com/docs/payments/place-a-hold-on-a-payment-method"
                    )
                else:
                    message = f"PaymentIntent {intent_id} does not have a successful charge."
                return invalid_request(None, message), 400
            remaining = unrefunded(intent)
            if remaining <= 0:
                message = f"Charge {charge} has already been refunded."
                return invalid_request("charge_already_refunded", message), 400
            amount = payload.get("amount")
            if amount is not None and (not str(amount).isdigit() or int(amount) <= 0):
                message = "This value must be greater than or equal to 1."
                return invalid_request("parameter_invalid_integer", message, "amount"), 400
            if amount is not None and int(amount) > remaining:
                currency = intent.get("currency", "eur")
                message = (
                    f"Refund amount ({money(int(amount), currency)}) is greater than "
                    f"charge amount ({money(remaining, currency)})"
                )
                return invalid_request(None, message, "amount"), 400
            return None

        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            intent = runtime.state.resources["stripe"]["payment_intents"][payload["payment_intent"]]
            charge = charge_of(intent)
            amount = int(payload.get("amount") or unrefunded(intent))
            created = now()
            transaction_id = stripe_id("txn")
            runtime.state.resources["stripe"]["balance_transactions"][transaction_id] = (
                billing.refund_balance_transaction(
                    transaction_id,
                    amount=amount,
                    currency=charge["currency"],
                    source=resource_id,
                    created=created,
                )
            )
            refund = objects.refund(
                resource_id,
                amount=amount,
                charge_record=charge,
                balance_transaction=transaction_id,
                created=created,
                metadata=nested(payload, "metadata"),
                reason=payload.get("reason"),
            )
            emit(request, "refund.created", refund, {})
            previous: dict[str, Any] = {"amount_refunded": charge["amount_refunded"]}
            charge["amount_refunded"] += amount
            if charge["amount_refunded"] >= charge["amount_captured"]:
                previous["refunded"] = charge["refunded"]
                charge["refunded"] = True
            previous["receipt_url"] = new_receipt(request, charge)
            emit(request, "charge.refunded", charge, previous)
            return refund

        def settle(refund: dict[str, Any]) -> None:
            """The acquirer reference arrives: ``refund.updated`` and ``charge.refund.updated``."""
            card = refund["destination_details"]["card"]
            previous = {"destination_details": {"card": {"reference": None, "reference_status":
                                                         card["reference_status"]}}}
            refund["destination_details"]["card"] = {
                "reference": objects.refund_reference(refund["id"]),
                "reference_status": "available",
                "reference_type": card["reference_type"],
                "type": card["type"],
            }
            emit(None, "refund.updated", refund, previous)
            emit(None, "charge.refund.updated", refund, previous)

        return await create_idempotent(
            request,
            operation="create_refund",
            resource="refunds",
            prefix="re",
            build=build,
            validate=validate,
            after=settle,
        )

    @router.get("/balance_transactions/{transaction_id}")
    async def retrieve_balance_transaction(transaction_id: str, request: Request) -> Response:
        """``BalanceTransaction.retrieve``: the fee Stripe kept on a captured card charge."""

        async def action() -> tuple[Any, int, Any]:
            async with runtime.state.lock:
                found = runtime.state.resources["stripe"]["balance_transactions"].get(
                    transaction_id
                )
                if found is None:
                    message = f"No such balance transaction: '{transaction_id}'"
                    return invalid_request("resource_missing", message, "id"), 404, None
                return json.loads(json.dumps(found)), 200, None

        return await execute(request, "retrieve_balance_transaction", action)

    def missing_customer(customer_id: str) -> dict[str, Any]:
        return invalid_request("resource_missing", f"No such customer: '{customer_id}'", "customer")

    @router.get("/invoices")
    async def list_invoices(request: Request) -> Response:
        """``Invoice.list`` newest first, filtered by ``customer`` and ``status``, paged by id."""

        async def action() -> tuple[Any, int, Any]:
            query = dict(request.query_params)
            customer_id = query.get("customer")
            status = query.get("status")
            try:
                limit = min(max(int(query.get("limit", 10)), 1), 100)
            except ValueError:
                limit = 10
            async with runtime.state.lock:
                stripe = runtime.state.resources["stripe"]
                if customer_id is not None and customer_id not in stripe["customers"]:
                    return missing_customer(customer_id), 400, query
                invoices = [
                    item
                    for item in reversed(stripe["invoices"].values())
                    if (customer_id is None or item["customer"] == customer_id)
                    and (status is None or item["status"] == status)
                ]
                body = billing.page(
                    json.loads(json.dumps(invoices)),
                    limit=limit,
                    starting_after=query.get("starting_after"),
                    ending_before=query.get("ending_before"),
                    url="/v1/invoices",
                )
            return body, 200, query

        return await execute(request, "list_invoices", action)

    @router.post("/billing_portal/sessions")
    async def create_billing_portal_session(request: Request) -> Response:
        """``billing_portal.Session.create``: a hosted portal session on the default
        configuration (created with the first session, like the Dashboard's default one)."""

        async def action() -> tuple[Any, int, Any]:
            payload = await form(request)
            customer_id = payload.get("customer")
            async with runtime.state.lock:
                stripe = runtime.state.resources["stripe"]
                if not customer_id:
                    message = "Must provide customer or customer_account."
                    return invalid_request("parameter_missing", message), 400, payload
                if customer_id not in stripe["customers"]:
                    return missing_customer(customer_id), 400, payload
                configurations = stripe["billing_portal_configurations"]
                configuration = payload.get("configuration")
                if configuration is None:
                    configuration = next(iter(configurations), None) or stripe_id("bpc")
                    configurations.setdefault(
                        configuration, {"id": configuration, "is_default": True}
                    )
                session_id = stripe_id("bps")
                session = billing.portal_session(
                    session_id,
                    configuration=configuration,
                    customer=customer_id,
                    created=now(),
                    locale=payload.get("locale"),
                    on_behalf_of=payload.get("on_behalf_of"),
                    return_url=payload.get("return_url"),
                    url=f"{lab_base(request)}/billing_portal/{session_id}",
                )
                stripe["billing_portal_sessions"][session_id] = session
            return session, 200, payload

        return await execute(request, "create_billing_portal_session", action)

    def lab_base(request: Request) -> str:
        return str(request.base_url).rstrip("/") + "/stripe/lab"

    @lab.get("/billing_portal/{session_id}", response_class=HTMLResponse)
    async def billing_portal_page(session_id: str) -> Response:
        """The hosted portal stand-in: who the session is for and the way back."""
        session = runtime.state.resources["stripe"]["billing_portal_sessions"].get(session_id)
        if session is None:
            return HTMLResponse("<h1>Session not found</h1>", status_code=404)
        back = session.get("return_url")
        link = f'<p><a href="{html.escape(back)}">Return</a></p>' if back else ""
        return HTMLResponse(
            "<!doctype html><title>Provider Lab · Stripe Billing Portal</title>"
            f"<h1>Billing Portal (Provider Lab)</h1><p>Customer {html.escape(session['customer'])}"
            f"</p>{link}"
        )

    @lab.get("/receipts/{charge_id}/{version}", response_class=HTMLResponse)
    async def receipt_page(charge_id: str, version: int) -> Response:
        """The charge's ``receipt_url`` (Stripe issues a new one at every change)."""
        charge = runtime.state.resources["stripe"]["charges"].get(charge_id)
        if charge is None or not charge["receipt_url"]:
            return HTMLResponse("<h1>Receipt not found</h1>", status_code=404)
        amount = money(charge["amount_captured"] or charge["amount"], charge["currency"])
        refunded = charge["amount_refunded"]
        line = f" · refunded {money(refunded, charge['currency'])}" if refunded else ""
        return HTMLResponse(
            "<!doctype html><title>Provider Lab · Stripe receipt</title>"
            f"<h1>Receipt (Provider Lab)</h1><p>{html.escape(amount)}{html.escape(line)}</p>"
        )

    @lab.post("/invoices", status_code=201)
    async def seed_invoice(request: Request) -> Response:
        """Lab stand-in for Stripe Billing issuing an invoice (the API only lists them).

        JSON body: ``customer`` (required, a Lab customer), ``amount`` (cents, required),
        ``currency`` (``eur``), ``status`` (``draft``, ``open``, ``paid`` out of band, ``void``;
        default ``open``), ``description``, ``line_description``, ``metadata``. Answers the
        invoice as ``Invoice.list`` will show it: the same as ``InvoiceItem.create`` +
        ``Invoice.create(auto_advance=false)`` + finalize (+ pay out of band, or void) in Stripe.
        """
        try:
            payload = json.loads(await request.body() or b"{}")
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            return JSONResponse({"error": "JSON object expected"}, status_code=422)
        status = payload.get("status", "open")
        amount = payload.get("amount")
        problems = []
        if status not in billing.INVOICE_STATUSES:
            problems.append(f"status must be one of {', '.join(billing.INVOICE_STATUSES)}")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
            problems.append("amount must be a non-negative integer (cents)")
        if problems:
            return JSONResponse({"error": "; ".join(problems)}, status_code=422)
        async with runtime.state.lock:
            stripe = runtime.state.resources["stripe"]
            customer = stripe["customers"].get(payload.get("customer"))
            if customer is None:
                return JSONResponse({"error": "customer not found in the Lab"}, status_code=404)
            created = now()
            invoice_id = stripe_id("in")
            metadata = {str(k): str(v) for k, v in (payload.get("metadata") or {}).items()}
            line = billing.invoice_line(
                stripe_id("il"),
                invoice_id=invoice_id,
                invoice_item_id=stripe_id("ii"),
                price_id=stripe_id("price"),
                product_id=stripe_id("prod"),
                amount=amount,
                currency=str(payload.get("currency", "eur")).lower(),
                description=payload.get("line_description"),
                metadata=metadata,
                created=created,
            )
            number = None
            if status != "draft":
                issued = sum(
                    1
                    for item in stripe["invoices"].values()
                    if item["customer"] == customer["id"] and item["number"]
                )
                prefix = billing.invoice_number_prefix(customer["id"])
                number = f"{prefix}-{issued + 1:04d}"
            base = lab_base(request)
            created_invoice = billing.invoice(
                invoice_id,
                customer=customer,
                status=status,
                number=number,
                line=line,
                description=payload.get("description"),
                metadata=metadata,
                created=created,
                finalized_at=None if status == "draft" else created,
                status_at=created if status in {"paid", "void"} else None,
                hosted_invoice_url=None if status == "draft" else f"{base}/invoices/{invoice_id}",
                invoice_pdf=None if status == "draft" else f"{base}/invoices/{invoice_id}/pdf",
            )
            stripe["invoices"][invoice_id] = created_invoice
        return JSONResponse(created_invoice, status_code=201)

    def finalized_invoice(invoice_id: str) -> dict[str, Any] | None:
        found = runtime.state.resources["stripe"]["invoices"].get(invoice_id)
        return found if found and found["status"] != "draft" else None

    @lab.get("/invoices/{invoice_id}", response_class=HTMLResponse)
    async def hosted_invoice(invoice_id: str) -> Response:
        """The ``hosted_invoice_url`` page."""
        found = finalized_invoice(invoice_id)
        if found is None:
            return HTMLResponse("<h1>Invoice not found</h1>", status_code=404)
        amount = money(found["amount_due"], found["currency"])
        return HTMLResponse(
            "<!doctype html><title>Provider Lab · Stripe invoice</title>"
            f"<h1>Invoice {html.escape(found['number'])}</h1>"
            f"<p>{html.escape(amount)} · {html.escape(found['status'])}</p>"
        )

    @lab.get("/invoices/{invoice_id}/pdf")
    async def invoice_pdf(invoice_id: str) -> Response:
        """The ``invoice_pdf`` document."""
        found = finalized_invoice(invoice_id)
        if found is None:
            return JSONResponse({"error": "invoice not found"}, status_code=404)
        text = f"Provider Lab invoice {found['number']} - {found['amount_due']} {found['currency']}"
        return Response(minimal_pdf(text), media_type="application/pdf")

    combined = APIRouter()
    combined.include_router(router)
    combined.include_router(lab)
    return combined
