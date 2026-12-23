from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

#: The Stripe API version the Lab answers as: the one stripe-python 14.4.0 (the SDK in the API's
#: ``requirements.lock``) sends by default. The API should pin the same ``stripe.api_version``.
STRIPE_API_VERSION = "2026-02-25.clover"


CAPTURABLE = {"requires_capture"}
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


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/stripe/v1", tags=["Stripe"])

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
        return response

    def stripe_id(prefix: str) -> str:
        return runtime.state.next_id(prefix).replace("-", "_", 1)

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
    ) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await form(request)
            idempotency_key = request.headers.get("idempotency-key")
            async with runtime.state.lock:
                resources = runtime.state.resources["stripe"]
                cache_key = f"{operation}:{idempotency_key}" if idempotency_key else None
                if cache_key and cache_key in resources["idempotency"]:
                    existing_id = resources["idempotency"][cache_key]
                    return resources[resource][existing_id], 200, payload
                refused = validate(payload) if validate else None
                if refused is not None:
                    return refused[0], refused[1], payload
                resource_id = stripe_id(prefix)
                created = build(resource_id, payload)
                resources[resource][resource_id] = created
                if cache_key:
                    resources["idempotency"][cache_key] = resource_id
            return created, 200, payload

        return await execute(request, operation, action)

    def payment_method(value: Any) -> str | None:
        """A test token such as ``pm_card_visa`` becomes a new PaymentMethod, like in Stripe."""
        if not value:
            return None
        if str(value).startswith("pm_card_"):
            return stripe_id("pm")
        return str(value)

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
            method = payment_method(payload.get("payment_method"))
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

    @router.post("/payment_intents")
    async def create_payment_intent(request: Request) -> Response:
        def build(resource_id: str, payload: dict[str, Any]) -> dict[str, Any]:
            """Off-session ``confirm=true`` with a card: authorised at once (test cards)."""
            amount = int(payload.get("amount", 0))
            method = payment_method(payload.get("payment_method"))
            manual = payload.get("capture_method") == "manual"
            confirmed = method is not None and truthy(payload.get("confirm"))
            if not confirmed:
                status = "requires_payment_method" if method is None else "requires_confirmation"
            else:
                status = "requires_capture" if manual else "succeeded"
            return {
                "id": resource_id,
                "object": "payment_intent",
                "amount": amount,
                "amount_capturable": amount if status == "requires_capture" else 0,
                "amount_received": amount if status == "succeeded" else 0,
                "canceled_at": None,
                "cancellation_reason": None,
                "capture_method": payload.get("capture_method", "automatic_async"),
                "client_secret": f"{resource_id}_secret_synthetic",
                "currency": payload.get("currency", "eur"),
                "customer": payload.get("customer"),
                "latest_charge": stripe_id("ch") if confirmed else None,
                "livemode": False,
                "metadata": nested(payload, "metadata"),
                "payment_method": method,
                "payment_method_types": listed(payload, "payment_method_types") or ["card"],
                "status": status,
            }

        return await create_idempotent(
            request,
            operation="create_payment_intent",
            resource="payment_intents",
            prefix="pi",
            build=build,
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
                result = dict(intent)
            return result, 200, payload

        return await execute(request, operation, action)

    @router.get("/payment_intents/{intent_id}")
    async def retrieve_payment_intent(intent_id: str, request: Request) -> Response:
        return await payment_intent_action(request, intent_id, "retrieve_payment_intent")

    @router.post("/payment_intents/{intent_id}/capture")
    async def capture_payment_intent(intent_id: str, request: Request) -> Response:
        def capture(intent: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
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
        """``Refund.create`` on a PaymentIntent: full or partial, never above what was received."""

        def unrefunded(intent: dict[str, Any]) -> int:
            return intent.get("amount_received", 0) - intent.get("amount_refunded", 0)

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
            amount = int(payload.get("amount") or unrefunded(intent))
            intent["amount_refunded"] = intent.get("amount_refunded", 0) + amount
            return {
                "id": resource_id,
                "object": "refund",
                "amount": amount,
                "charge": intent.get("latest_charge"),
                "currency": intent.get("currency", "eur"),
                "payment_intent": intent["id"],
                "payment_method": intent.get("payment_method"),
                "reason": payload.get("reason"),
                "metadata": nested(payload, "metadata"),
                "status": "succeeded",
            }

        return await create_idempotent(
            request,
            operation="create_refund",
            resource="refunds",
            prefix="re",
            build=build,
            validate=validate,
        )

    return router
