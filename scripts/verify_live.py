"""Compare the Lab with the providers' real test environments (STA-51, part (d) of STA-12).

Usage::

    python scripts/verify_live.py                                  # plan only: no network call
    python scripts/verify_live.py --live \
        --env-file ../api/.env --env-file ../api/.env.local \
        --providers stripe,channex,alloggiati --out var/verify-live

Nothing leaves the machine without ``--live``: without it the script prints the plan and exits,
so it never runs in CI or in the nightly suite. With ``--live`` every provider also needs its
variables (read from the environment or from ``--env-file``; values are never printed):

========== ============================================== =========================================
Provider   Variables                                      Guard, checked before any call
========== ============================================== =========================================
stripe     STRIPE_PRIVATE_KEY                             key starts with ``sk_test_``/``rk_test_``
channex    CHANNEX_API_KEY, CHANNEX_BASE_URL              host is exactly ``staging.channex.io``
alloggiati ALLOGGIATI_UTENTE, ALLOGGIATI_PASSWORD,        closed list of operations: GenerateToken,
           ALLOGGIATI_WSKEY                               Authentication_Test, Test, Tabella
========== ============================================== =========================================

Every scenario sends the same synthetic request to the Lab (in process) and to the test
environment, then compares status code, response structure (paths and JSON types, or SOAP
element paths), the fields the API reads, and error codes. Objects written to Channex staging
carry the ``PLAB-VERIFY-`` prefix and are deleted at the end (a sweep also removes leftovers of
earlier runs); Stripe test objects carry it in their metadata.

The report holds no secret: bodies are reduced to their shape, identifiers and tokens are masked
(:func:`redact`). Exit code: 0 when every compared operation matches, 1 otherwise, 2 on a guard
or configuration error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

PREFIX = "PLAB-VERIFY-"
STRIPE_API_VERSION = "2026-02-25.clover"
STRIPE_BASE = "https://api.stripe.com/v1"
CHANNEX_HOST = "staging.channex.io"
ALLOGGIATI_URL = "https://alloggiatiweb.poliziadistato.it/service/Service.asmx"
#: The only Alloggiati operations this client can emit. ``Send`` and ``Ricevuta`` are forbidden
#: by STA-51 and deliberately not implemented: there is no code path that builds them.
ALLOGGIATI_ALLOWED = frozenset({"GenerateToken", "Authentication_Test", "Test", "Tabella"})

PROVIDER_VARIABLES = {
    "stripe": ("STRIPE_PRIVATE_KEY",),
    "channex": ("CHANNEX_API_KEY", "CHANNEX_BASE_URL"),
    "alloggiati": ("ALLOGGIATI_UTENTE", "ALLOGGIATI_PASSWORD", "ALLOGGIATI_WSKEY"),
}


class GuardError(RuntimeError):
    """A safety guard refused the configuration: no call was made."""


# -- Environment ------------------------------------------------------------------------------


def read_env_files(paths: list[Path]) -> dict[str, str]:
    """``KEY=value`` lines of the given files, later files winning. Values are never printed."""
    values: dict[str, str] = {}
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*)$", line)
            if not match:
                continue
            raw = match.group(2).strip()
            if raw[:1] in {'"', "'"} and raw[-1:] == raw[:1]:
                raw = raw[1:-1]
            else:
                raw = raw.split(" #", 1)[0].strip()
            values[match.group(1)] = raw
    return values


def guard_stripe(env: dict[str, str]) -> None:
    if not env["STRIPE_PRIVATE_KEY"].startswith(("sk_test_", "rk_test_")):
        raise GuardError("STRIPE_PRIVATE_KEY is not a test-mode key: refusing to call Stripe")


def guard_channex(env: dict[str, str]) -> None:
    if urlparse(env["CHANNEX_BASE_URL"]).hostname != CHANNEX_HOST:
        raise GuardError(f"CHANNEX_BASE_URL host is not {CHANNEX_HOST}: refusing to call Channex")


def guard_alloggiati_operation(operation: str) -> None:
    if operation not in ALLOGGIATI_ALLOWED:
        raise GuardError(f"Alloggiati operation {operation} is outside the allowed list")


GUARDS: dict[str, Callable[[dict[str, str]], None]] = {
    "stripe": guard_stripe,
    "channex": guard_channex,
    "alloggiati": lambda env: None,
}


# -- Redaction --------------------------------------------------------------------------------

_ID_PATTERNS = [
    (re.compile(r"\b(?:sk|rk|pk)_(?:test|live)_[A-Za-z0-9]+"), "<key>"),
    (re.compile(r"\bwhsec_[A-Za-z0-9]+"), "<secret>"),
    (re.compile(r"\b(?:acct|cus|seti|pi|pm|ch|py|re|tr|txn|src|card|req|evt|in|il|ii|bps|bpc"
                r"|price|prod)_[A-Za-z0-9]{6,}"), "<id>"),
    # Hosted invoice, invoice PDF and Billing Portal URLs carry a bearer secret.
    (re.compile(r"\b(?:test|live)_[A-Za-z0-9]{20,}"), "<secret>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
     "<uuid>"),
    (re.compile(r"_secret_[A-Za-z0-9]+"), "_secret_<masked>"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
]


def redact(text: str, secrets: list[str] | None = None) -> str:
    for secret in secrets or []:
        if secret:
            text = text.replace(secret, "<secret>")
    for pattern, replacement in _ID_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# -- Shapes and comparison --------------------------------------------------------------------


def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


#: Object keys that are data, not field names: UUIDs, dates, Lab ids (``chx-room-000001``).
DYNAMIC_KEY = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|\d{4}-\d{2}-\d{2}|[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d{6})$",
    re.I,
)


def shape(value: Any, path: str = "$") -> dict[str, str]:
    """Flatten a JSON document into ``path -> type``; array items share the ``[]`` path and
    dynamic object keys (ids, dates) share ``{*}``."""
    result = {path: json_type(value)}
    if isinstance(value, dict):
        for key, child in value.items():
            name = "{*}" if DYNAMIC_KEY.match(str(key)) else key
            for child_path, child_type in shape(child, f"{path}.{name}").items():
                result.setdefault(child_path, child_type)
    elif isinstance(value, list):
        for child in value:
            for child_path, child_type in shape(child, f"{path}[]").items():
                result.setdefault(child_path, child_type)
    return result


#: Object keys that are identifiers (UUIDs or Lab ids), not dates.
ID_KEY = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d{6})$",
    re.I,
)


def mask_ids(value: Any) -> Any:
    if isinstance(value, dict):
        return {("<id>" if ID_KEY.match(str(k)) else k): mask_ids(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_ids(v) for v in value]
    return value


def pick(document: Any, path: str) -> Any:
    """Value at a dotted path (``data.attributes.title``); ``...`` marks a missing value."""
    current = document
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return ...
    return current


@dataclass
class Exchange:
    status: int
    body: Any
    text: str


@dataclass
class Comparison:
    provider: str
    operation: str
    step: str
    verdict: str  # match | differs | not_verified
    lab_status: int | None = None
    live_status: int | None = None
    differences: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    live_only_fields: list[str] = field(default_factory=list)


def compare_json(
    provider: str,
    operation: str,
    step: str,
    lab: Exchange,
    live: Exchange,
    *,
    consumed: tuple[str, ...] = (),
    equal: tuple[str, ...] = (),
    error_fields: tuple[str, ...] = (),
    forbidden_live: str | None = None,
    normalized: tuple[str, ...] = (),
    ignore: tuple[str, ...] = (),
) -> Comparison:
    """Same status; Lab paths exist live with the same type; consumed fields present on both
    sides; ``equal`` fields hold the same value; ``error_fields`` hold the same value;
    ``normalized`` fields hold the same value once object keys that are ids are masked (ARI
    grids are keyed by room type and rate plan ids, which differ between Lab and staging)."""
    result = Comparison(provider, operation, step, "match", lab.status, live.status)
    if forbidden_live and live.status == 403:
        result.verdict = "not_verified"
        result.notes.append(forbidden_live)
        return result
    if lab.status != live.status:
        result.differences.append(f"status: Lab {lab.status}, live {live.status}")
    lab_shape, live_shape = shape(lab.body), shape(live.body)
    for path, lab_type in sorted(lab_shape.items()):
        if ignore and path.startswith(ignore):
            continue
        live_type = live_shape.get(path)
        if live_type is None:
            result.differences.append(f"{path}: only in the Lab ({lab_type})")
        elif live_type != lab_type:
            if "null" in (live_type, lab_type):
                result.notes.append(f"{path}: Lab {lab_type}, live {live_type} (nullable)")
            else:
                result.differences.append(f"{path}: Lab {lab_type}, live {live_type}")
    for path in consumed:
        for side, body in (("Lab", lab.body), ("live", live.body)):
            if pick(body, path) is ...:
                result.differences.append(f"consumed field {path} missing on {side}")
    for path in normalized:
        lab_value, live_value = mask_ids(pick(lab.body, path)), mask_ids(pick(live.body, path))
        if lab_value != live_value:
            result.differences.append(
                f"{path}: Lab {redact(repr(lab_value))[:300]}, "
                f"live {redact(repr(live_value))[:300]}"
            )
    for path in equal + error_fields:
        lab_value, live_value = pick(lab.body, path), pick(live.body, path)
        if lab_value != live_value:
            result.differences.append(
                f"{path}: Lab {redact(repr(lab_value))}, live {redact(repr(live_value))}"
            )
    result.live_only_fields = sorted(
        path for path in live_shape if path not in lab_shape and path.count(".") <= 2
    )
    if result.differences:
        result.verdict = "differs"
    return result


def xml_paths(text: str) -> dict[str, str]:
    """SOAP envelope as ``element path -> text kind`` (namespaces kept, values reduced)."""
    root = ET.fromstring(text.encode("utf-8"))
    paths: dict[str, str] = {}

    def walk(element: ET.Element, prefix: str) -> None:
        path = f"{prefix}/{element.tag}"
        value = (element.text or "").strip()
        kind = "empty" if not value else ("boolean" if value in {"true", "false"} else "text")
        paths.setdefault(path, kind)
        for child in element:
            walk(child, path)

    walk(root, "")
    return paths


def local_value(text: str, name: str) -> str | None:
    root = ET.fromstring(text.encode("utf-8"))
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == name:
            return element.text or ""
    return None


def local_values(text: str, name: str) -> list[str]:
    root = ET.fromstring(text.encode("utf-8"))
    return [e.text or "" for e in root.iter() if e.tag.rsplit("}", 1)[-1] == name]


def compare_soap(
    operation: str,
    step: str,
    lab: Exchange,
    live: Exchange,
    *,
    equal: tuple[str, ...] = (),
) -> Comparison:
    result = Comparison("alloggiati", operation, step, "match", lab.status, live.status)
    if lab.status != live.status:
        result.differences.append(f"HTTP status: Lab {lab.status}, live {live.status}")
    lab_paths, live_paths = xml_paths(lab.text), xml_paths(live.text)
    for path in sorted(set(lab_paths) | set(live_paths)):
        if path not in live_paths:
            result.differences.append(f"{path}: only in the Lab")
        elif path not in lab_paths:
            result.differences.append(f"{path}: only live")
        elif lab_paths[path] != live_paths[path]:
            if "empty" in (lab_paths[path], live_paths[path]):
                result.notes.append(f"{path}: Lab {lab_paths[path]}, live {live_paths[path]}")
            else:
                result.differences.append(
                    f"{path}: Lab {lab_paths[path]}, live {live_paths[path]}"
                )
    for name in equal:
        lab_value, live_value = local_values(lab.text, name), local_values(live.text, name)
        if lab_value != live_value:
            result.differences.append(
                f"{name}: Lab {redact(repr(lab_value))[:300]}, "
                f"live {redact(repr(live_value))[:300]}"
            )
    if result.differences:
        result.verdict = "differs"
    return result


# -- Transports -------------------------------------------------------------------------------


class Target:
    """One side of the comparison: ``lab`` (in-process ASGI app) or ``live`` (test env)."""

    def __init__(self, name: str, client: Any, base: str) -> None:
        self.name = name
        self.client = client
        self.base = base.rstrip("/")

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        json_body: Any = None,
    ) -> Exchange:
        kwargs: dict[str, Any] = {"headers": headers or {}}
        if json_body is not None:
            kwargs["content"] = json.dumps(json_body)
            kwargs["headers"] = {"content-type": "application/json", **kwargs["headers"]}
        elif content is not None:
            kwargs["content"] = content
        if self.name == "live":
            kwargs["timeout"] = 60
        response = self.client.request(method, f"{self.base}{path}", **kwargs)
        text = response.text
        try:
            body = response.json()
        except ValueError:
            body = None
        return Exchange(response.status_code, body, text)


@contextmanager
def lab_client() -> Iterator[Any]:
    from fastapi.testclient import TestClient

    from provider_lab.provider_gateway.app import create_provider_app
    from provider_lab.runtime import Runtime

    runtime = Runtime()
    # The Lab clock starts at 2026-01-01; the live services run on the real date (Alloggiati
    # accepts only today's or yesterday's arrival).
    runtime.state.clock.set(datetime.now(UTC))
    with TestClient(create_provider_app(runtime)) as client:
        client.lab_runtime = runtime  # Lab state the API would learn from webhooks (charges)
        yield client


@contextmanager
def live_client() -> Iterator[Any]:
    import httpx

    with httpx.Client(follow_redirects=False) as client:
        yield client


def form_encode(data: dict[str, Any]) -> str:
    """Encode like stripe-python: nested dicts as ``a[b]``, lists as ``a[0]``."""
    pairs: list[tuple[str, str]] = []

    def add(key: str, value: Any) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                add(f"{key}[{child_key}]", child)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                add(f"{key}[{index}]", child)
        elif isinstance(value, bool):
            pairs.append((key, "true" if value else "false"))
        elif value is not None:
            pairs.append((key, str(value)))

    for key, value in data.items():
        add(key, value)
    return urlencode(pairs)


# -- Stripe -----------------------------------------------------------------------------------

PI_CONSUMED = ("id", "status", "metadata", "amount_received", "amount", "currency",
               "payment_method")
STRIPE_ERROR = ("error.type", "error.code")


def run_stripe(env: dict[str, str], run_id: str, lab: Target, live: Target) -> list[Comparison]:
    guard_stripe(env)
    key = env["STRIPE_PRIVATE_KEY"]
    results: list[Comparison] = []
    ids: dict[str, dict[str, str]] = {"lab": {}, "live": {}}
    tag = f"{PREFIX}{run_id}"
    run_started = int(time.time()) - 5

    def call(
        target: Target, method: str, path: str, data: dict[str, Any] | None = None,
        *, idempotency: str | None = None, auth: bool = True,
    ) -> Exchange:
        headers = {"stripe-version": STRIPE_API_VERSION}
        if auth:
            headers["authorization"] = (
                f"Bearer {key}" if target.name == "live" else "Bearer sk_test_synthetic"
            )
        if idempotency:
            headers["idempotency-key"] = f"{tag}-{idempotency}"
        if method == "POST":
            headers["content-type"] = "application/x-www-form-urlencoded"
            return target.request(method, path, headers=headers,
                                  content=form_encode(data or {}))
        query = f"?{form_encode(data)}" if data else ""
        return target.request(method, f"{path}{query}", headers=headers)

    def both(operation: str, step: str, build: Callable[[Target, dict[str, str]], Exchange],
             **compare: Any) -> tuple[Exchange, Exchange]:
        lab_x = build(lab, ids["lab"])
        live_x = build(live, ids["live"])
        results.append(compare_json("stripe", operation, step, lab_x, live_x, **compare))
        return lab_x, live_x

    metadata = {"plab_verify": tag, "booking": tag}
    lab_x, live_x = both(
        "create_customer", "Customer.create with metadata and idempotency key",
        lambda t, _: call(t, "POST", "/customers", {"metadata": metadata, "name": tag},
                          idempotency="customer"),
        consumed=("id",), equal=("object", "metadata"),
    )
    ids["lab"]["customer"] = lab_x.body.get("id", "")
    ids["live"]["customer"] = live_x.body.get("id", "")

    lab_x, live_x = both(
        "create_setup_intent", "SetupIntent.create off_session, confirm, card only",
        lambda t, i: call(t, "POST", "/setup_intents", {
            "customer": i["customer"], "payment_method": "pm_card_visa", "usage": "off_session",
            "confirm": True, "payment_method_types": ["card"], "metadata": metadata,
        }),
        consumed=("id", "status"), equal=("object", "status", "usage"),
    )
    ids["lab"]["payment_method"] = pick(lab_x.body, "payment_method") or "pm_card_visa"
    live_pm = pick(live_x.body, "payment_method")
    ids["live"]["payment_method"] = live_pm if isinstance(live_pm, str) else "pm_card_visa"

    def hold(t: Target, i: dict[str, str], amount: int, name: str) -> Exchange:
        return call(t, "POST", "/payment_intents", {
            "amount": amount, "currency": "eur", "customer": i["customer"],
            "payment_method": i["payment_method"], "off_session": True, "confirm": True,
            "capture_method": "manual", "payment_method_types": ["card"], "metadata": metadata,
        }, idempotency=name)

    lab_x, live_x = both(
        "create_payment_intent", "PaymentIntent.create off-session manual-capture hold",
        lambda t, i: hold(t, i, 12000, "hold-1"),
        consumed=PI_CONSUMED,
        equal=("object", "status", "amount", "amount_capturable", "amount_received",
               "capture_method", "currency", "metadata"),
    )
    ids["lab"]["intent"] = lab_x.body.get("id", "")
    ids["live"]["intent"] = live_x.body.get("id", "")
    ids["lab"]["charge"] = lab_x.body.get("latest_charge") or ""
    ids["live"]["charge"] = live_x.body.get("latest_charge") or ""

    def charge_transaction(t: Target, i: dict[str, str]) -> str:
        """The charge's balance transaction id: the API reads it from the charge webhook.
        Stripe sets it asynchronously after the capture; the Lab keeps it in its state."""
        if t.name == "lab":
            charge = t.client.lab_runtime.state.resources["stripe"]["charges"].get(i["charge"])
            return (charge or {}).get("balance_transaction") or "txn_PLABVERIFYnone"
        for _ in range(30):
            found = call(t, "GET", f"/charges/{i['charge']}").body or {}
            if found.get("balance_transaction"):
                return found["balance_transaction"]
            time.sleep(2)
        return "txn_PLABVERIFYnone"

    both(
        "create_payment_intent", "PaymentIntent.create repeated with the same idempotency key",
        lambda t, i: hold(t, i, 12000, "hold-1"),
        consumed=PI_CONSUMED, equal=("object", "status", "amount"),
    )
    both(
        "retrieve_payment_intent", "PaymentIntent.retrieve",
        lambda t, i: call(t, "GET", f"/payment_intents/{i['intent']}"),
        consumed=PI_CONSUMED, equal=("object", "status", "amount", "amount_capturable"),
    )
    both(
        "capture_payment_intent", "PaymentIntent.capture partial (amount_to_capture)",
        lambda t, i: call(t, "POST", f"/payment_intents/{i['intent']}/capture",
                          {"amount_to_capture": 8000}),
        consumed=("amount_received",),
        equal=("object", "status", "amount_received", "amount_capturable"),
    )
    lab_x, live_x = both(
        "retrieve_balance_transaction", "BalanceTransaction.retrieve of the captured charge",
        lambda t, i: call(t, "GET", f"/balance_transactions/{charge_transaction(t, i)}"),
        consumed=("fee", "currency"),
        equal=("object", "type", "status", "amount", "fee", "net", "currency", "fee_details",
               "reporting_category", "balance_type", "description", "exchange_rate"),
    )
    both(
        "retrieve_balance_transaction", "BalanceTransaction.retrieve of an unknown id (error)",
        lambda t, i: call(t, "GET", "/balance_transactions/txn_PLABVERIFYmissing0000"),
        error_fields=STRIPE_ERROR + ("error.param",),
    )
    lab_x, live_x = both(
        "create_refund", "Refund.create partial on the captured intent",
        lambda t, i: call(t, "POST", "/refunds", {
            "payment_intent": i["intent"], "amount": 3000,
            "metadata": {"reason": "lost_nights", "plab_verify": tag},
        }, idempotency="refund-1"),
        consumed=("id", "status", "amount"),
        equal=("object", "status", "amount", "currency", "metadata", "reason",
               "destination_details"),
    )
    ids["lab"]["refund_txn"] = pick(lab_x.body, "balance_transaction") or "txn_PLABVERIFYnone"
    ids["live"]["refund_txn"] = pick(live_x.body, "balance_transaction") or "txn_PLABVERIFYnone"
    both(
        "retrieve_balance_transaction", "BalanceTransaction.retrieve of the refund",
        lambda t, i: call(t, "GET", f"/balance_transactions/{i['refund_txn']}"),
        consumed=("fee", "currency"),
        equal=("object", "type", "status", "amount", "fee", "net", "currency", "fee_details",
               "reporting_category", "balance_type", "description", "exchange_rate"),
    )
    both(
        "create_refund", "Refund.create above the unrefunded amount (error)",
        lambda t, i: call(t, "POST", "/refunds", {"payment_intent": i["intent"],
                                                  "amount": 999999}),
        error_fields=STRIPE_ERROR + ("error.param",),
    )
    both(
        "create_refund", "Refund.create without payment_intent (error)",
        lambda t, i: call(t, "POST", "/refunds", {"amount": 100}),
        error_fields=STRIPE_ERROR,
    )

    lab_x, live_x = both(
        "create_payment_intent", "PaymentIntent.create second hold (to cancel)",
        lambda t, i: hold(t, i, 5000, "hold-2"),
        consumed=PI_CONSUMED, equal=("object", "status", "amount"),
    )
    ids["lab"]["intent2"] = lab_x.body.get("id", "")
    ids["live"]["intent2"] = live_x.body.get("id", "")
    both(
        "cancel_payment_intent", "PaymentIntent.cancel on a held intent",
        lambda t, i: call(t, "POST", f"/payment_intents/{i['intent2']}/cancel"),
        consumed=PI_CONSUMED,
        equal=("object", "status", "amount_capturable", "cancellation_reason"),
    )
    both(
        "capture_payment_intent", "PaymentIntent.capture on a canceled intent (error)",
        lambda t, i: call(t, "POST", f"/payment_intents/{i['intent2']}/capture"),
        error_fields=STRIPE_ERROR,
    )
    both(
        "retrieve_payment_intent", "PaymentIntent.retrieve of an unknown id (error)",
        lambda t, i: call(t, "GET", "/payment_intents/pi_PLABVERIFYmissing0000"),
        error_fields=STRIPE_ERROR,
    )
    both(
        "create_customer", "request without API key (error)",
        lambda t, i: call(t, "POST", "/customers", {}, auth=False),
        error_fields=("error.type",),
    )
    for role, capture_method in (("intent_auto", None), ("intent_sync", "automatic")):
        lab_x, live_x = both(
            "create_payment_intent",
            f"PaymentIntent.create off-session, capture_method {capture_method or 'default'}",
            lambda t, i, method=capture_method, name=role: call(t, "POST", "/payment_intents", {
                "amount": 12000, "currency": "eur", "customer": i["customer"],
                "payment_method": i["payment_method"], "off_session": True, "confirm": True,
                "capture_method": method, "payment_method_types": ["card"],
                "metadata": metadata,
            }, idempotency=name),
            consumed=PI_CONSUMED,
            equal=("object", "status", "amount", "amount_capturable", "amount_received",
                   "capture_method", "currency", "metadata"),
        )
        ids["lab"][role] = lab_x.body.get("id", "")
        ids["live"][role] = live_x.body.get("id", "")
    lab_x, live_x = both(
        "create_payment_intent", "PaymentIntent.create with a declined card (error)",
        lambda t, i: call(t, "POST", "/payment_intents", {
            "amount": 1500, "currency": "eur", "payment_method": "pm_card_chargeDeclined",
            "confirm": True, "payment_method_types": ["card"], "metadata": metadata,
        }, idempotency="declined-1"),
        error_fields=STRIPE_ERROR + ("error.decline_code", "error.message", "error.advice_code",
                                     "error.payment_intent.status",
                                     "error.payment_intent.payment_method",
                                     "error.payment_intent.last_payment_error.code",
                                     "error.payment_intent.last_payment_error.message",
                                     "error.payment_method.card.last4"),
    )
    ids["lab"]["intent_declined"] = pick(lab_x.body, "error.payment_intent.id") or ""
    ids["live"]["intent_declined"] = pick(live_x.body, "error.payment_intent.id") or ""
    results.extend(compare_stripe_events(call, ids, lab, live, run_started))
    run_stripe_billing(call, both, ids, tag, live)
    results.append(Comparison(
        "stripe", "create_transfer", "Transfer.create", "not_verified",
        notes=["Stripe Connect is not configured on the test account (excluded by STA-51)"],
    ))
    return results


#: The payment events the Lab sends (STA-70), compared with ``GET /v1/events`` of the run.
STRIPE_EVENT_TYPES = (
    "payment_intent.created", "payment_intent.amount_capturable_updated",
    "payment_intent.succeeded", "payment_intent.canceled", "payment_intent.payment_failed",
    "charge.succeeded", "charge.captured", "charge.updated", "charge.failed", "charge.refunded",
    "refund.created", "refund.updated", "charge.refund.updated",
)
#: The intents of the run, by role: the events of each are compared type by type.
EVENT_ROLES = {"intent": "manual hold, partial capture, partial refund",
               "intent2": "manual hold, canceled",
               "intent_auto": "automatic_async capture (default)",
               "intent_sync": "automatic capture", "intent_declined": "declined card"}
#: Fields of ``data.object`` the API reads (payments/stripe_webhook_service.py on main and
#: payments/collection_fee_delivery.py on fix/4003-collection-fee-port).
EVENT_CONSUMED = {
    "payment_intent": ("data.object.id", "data.object.amount_received", "data.object.currency",
                       "data.object.metadata", "data.object.latest_charge"),
    "charge": ("data.object.id", "data.object.payment_intent", "data.object.currency",
               "data.object.amount_refunded", "data.object.balance_transaction"),
    "refund": ("data.object.id", "data.object.payment_intent", "data.object.charge"),
}
EVENT_EQUAL = ("object", "type", "livemode", "pending_webhooks", "data.object.object",
               "data.object.status", "data.object.amount", "data.object.currency",
               "data.object.metadata", "data.object.livemode")
EVENT_EQUAL_BY_OBJECT = {
    "payment_intent": ("data.object.amount_capturable", "data.object.amount_received",
                       "data.object.capture_method", "data.object.cancellation_reason",
                       "data.object.payment_method_types", "data.object.confirmation_method",
                       "data.object.last_payment_error.code",
                       "data.object.last_payment_error.decline_code",
                       "data.object.last_payment_error.message"),
    "charge": ("data.object.captured", "data.object.amount_captured",
               "data.object.amount_refunded", "data.object.refunded", "data.object.paid",
               "data.object.disputed", "data.object.failure_code",
               "data.object.failure_message", "data.object.outcome.type",
               "data.object.outcome.network_status", "data.object.outcome.reason",
               "data.object.outcome.seller_message",
               "data.object.payment_method_details.type",
               "data.object.payment_method_details.card.brand",
               "data.object.payment_method_details.card.last4",
               "data.object.payment_method_details.card.funding",
               "data.object.payment_method_details.card.amount_authorized"),
    "refund": ("data.object.reason", "data.object.destination_details.type",
               "data.object.destination_details.card.reference_status",
               "data.object.destination_details.card.reference_type"),
}


def compare_stripe_events(call: Callable[..., Exchange], ids: dict[str, dict[str, str]],
                          lab: Target, live: Target, run_started: int) -> list[Comparison]:
    """The webhook events of the run's payments: the Lab's (recorded, not sent: no endpoint
    is configured in the in-process Lab) against those test mode generated, read with
    ``GET /v1/events``. No webhook endpoint is registered on the account.

    Events are paired by intent role and type. ``/v1/events`` renders them in the account's
    default API version, the Lab in the endpoint's (``2026-02-25.clover``): ``api_version`` is
    compared as a type only, and fields only one of the two versions has show up as live-only.
    """
    results: list[Comparison] = []
    roles = {side: {ids[side].get(role): role for role in EVENT_ROLES if ids[side].get(role)}
             for side in ("lab", "live")}

    def role_of(side: str, event: dict[str, Any]) -> str | None:
        data_object = event["data"]["object"]
        owner = data_object["id"] if data_object["object"] == "payment_intent" else (
            data_object.get("payment_intent"))
        return roles[side].get(owner)

    def live_events() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        query: dict[str, Any] = {"created[gte]": run_started, "limit": 100,
                                 "types": list(STRIPE_EVENT_TYPES)}
        while True:
            page = call(live, "GET", "/events", query).body or {}
            found.extend(page.get("data") or [])
            if not page.get("has_more") or not page.get("data"):
                return found
            query["starting_after"] = page["data"][-1]["id"]

    def grouped(side: str, events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        by_role: dict[str, list[dict[str, Any]]] = {}
        for event in sorted(events, key=lambda e: e["created"]):
            role = role_of(side, event)
            if role:
                by_role.setdefault(role, []).append(event)
        return by_role

    lab_events = grouped("lab", lab.client.lab_runtime.stripe_webhooks.events())
    # Stripe adds charge.updated (balance transaction) and refund.updated (acquirer reference)
    # seconds after the request: wait until the live side has as many events as the Lab.
    expected = sum(len(events) for events in lab_events.values())
    live_grouped: dict[str, list[dict[str, Any]]] = {}
    for _ in range(30):
        live_grouped = grouped("live", live_events())
        if sum(len(events) for events in live_grouped.values()) >= expected:
            break
        time.sleep(3)

    for role, description in EVENT_ROLES.items():
        lab_types = [e["type"] for e in lab_events.get(role, [])]
        live_types = [e["type"] for e in live_grouped.get(role, [])]
        sequence = Comparison("stripe", "webhook_events", f"event sequence: {description}",
                              "match", notes=[f"live: {', '.join(live_types) or '-'}"])
        if sorted(lab_types) != sorted(live_types):
            sequence.differences.append(f"Lab {lab_types}, live {live_types}")
            sequence.verdict = "differs"
        results.append(sequence)
        live_by_type: dict[str, list[dict[str, Any]]] = {}
        for event in live_grouped.get(role, []):
            live_by_type.setdefault(event["type"], []).append(event)
        for event in lab_events.get(role, []):
            twins = live_by_type.get(event["type"]) or []
            if not twins:
                continue
            twin = twins.pop(0)
            kind = event["data"]["object"]["object"]
            result = compare_json(
                "stripe", "webhook_events", f"{event['type']} ({description})",
                Exchange(200, event, ""), Exchange(200, twin, ""),
                consumed=("id", "type", "created", "data.object") + EVENT_CONSUMED.get(kind, ()),
                equal=EVENT_EQUAL + EVENT_EQUAL_BY_OBJECT.get(kind, ()),
            )
            result.operation = f"event:{event['type']}"
            lab_previous = sorted(event["data"].get("previous_attributes") or {})
            live_previous = sorted(twin["data"].get("previous_attributes") or {})
            if ("previous_attributes" in event["data"]) != ("previous_attributes" in twin["data"]):
                result.differences.append("data.previous_attributes present on one side only")
            if lab_previous != live_previous:
                result.differences.append(
                    f"previous_attributes keys: Lab {lab_previous}, live {live_previous}")
            result.notes.append(f"api_version: live {twin.get('api_version')} (account default,"
                                f" rendered by /v1/events), Lab {event.get('api_version')}")
            if result.differences:
                result.verdict = "differs"
            results.append(result)
    return results


INVOICE_CONSUMED = tuple(
    f"data.0.{name}" for name in (
        "id", "number", "status", "amount_due", "amount_paid", "currency", "created",
        "period_start", "period_end", "invoice_pdf", "hosted_invoice_url",
    )
)
#: Deterministic invoice fields compared value by value, for the newest two invoices.
INVOICE_EQUAL = tuple(
    f"data.{index}.{name}" for index in (0, 1) for name in (
        "object", "status", "amount_due", "amount_paid", "amount_remaining", "currency",
        "customer_name", "description", "metadata", "billing_reason", "collection_method",
        "auto_advance", "attempt_count", "automatic_tax", "issuer", "payment_settings",
        "livemode", "total", "subtotal", "starting_balance", "ending_balance",
        "lines.data.0.amount", "lines.data.0.description", "lines.data.0.metadata",
        "lines.data.0.quantity", "lines.data.0.pricing.type", "lines.data.0.parent.type",
    )
)
PORTAL_RETURN_URL = "https://example.com/plab-verify"


def run_stripe_billing(call: Callable[..., Exchange], both: Callable[..., Any],
                       ids: dict[str, dict[str, str]], tag: str, live: Target) -> None:
    """Invoice.list and billing_portal.Session.create (STA-66) on the run's synthetic customer.

    Two invoices are issued for it: in Stripe with InvoiceItem.create + Invoice.create
    (``auto_advance=false``, so Stripe never charges) + finalize, the second paid out of band
    (no money moves); in the Lab with ``POST /stripe/lab/invoices``. The open one is voided at the
    end. The Billing Portal step creates only a session, with a harmless ``return_url``."""
    metadata = {"plab_verify": tag}

    def issue(t: Target, i: dict[str, str], name: str, status: str) -> None:
        line = f"{tag} {name}"
        if t.name == "lab":
            t.client.post("/stripe/lab/invoices", json={
                "customer": i["customer"], "amount": 4900, "currency": "eur", "status": status,
                "description": line, "line_description": f"{line} line", "metadata": metadata,
            })
            return
        call(t, "POST", "/invoiceitems", {
            "customer": i["customer"], "amount": 4900, "currency": "eur",
            "description": f"{line} line", "metadata": metadata,
        }, idempotency=f"{name}-item")
        draft = call(t, "POST", "/invoices", {
            "customer": i["customer"], "auto_advance": False, "description": line,
            "pending_invoice_items_behavior": "include", "metadata": metadata,
        }, idempotency=f"{name}-invoice").body or {}
        i[name] = draft.get("id", "")
        call(t, "POST", f"/invoices/{i[name]}/finalize", {"auto_advance": False})
        if status == "paid":
            call(t, "POST", f"/invoices/{i[name]}/pay", {"paid_out_of_band": True})

    def invoices(t: Target, i: dict[str, str], **query: Any) -> Exchange:
        return call(t, "GET", "/invoices", {"customer": i["customer"], **query})

    both(
        "list_invoices", "Invoice.list of a customer without invoices",
        lambda t, i: invoices(t, i, limit=100),
        equal=("object", "data", "has_more", "url"),
    )

    def issued_then_listed(t: Target, i: dict[str, str]) -> Exchange:
        issue(t, i, "invoice-open", "open")
        issue(t, i, "invoice-paid", "paid")
        return invoices(t, i, limit=100)

    both(
        "list_invoices", "Invoice.list after two invoices (open, paid out of band)",
        issued_then_listed,
        consumed=INVOICE_CONSUMED,
        equal=("object", "has_more", "url") + INVOICE_EQUAL,
    )
    lab_x, live_x = both(
        "list_invoices", "Invoice.list limit=1 (first page)",
        lambda t, i: invoices(t, i, limit=1),
        consumed=INVOICE_CONSUMED, equal=("object", "has_more", "data.0.status"),
    )
    ids["lab"]["first_invoice"] = pick(lab_x.body, "data.0.id") or ""
    ids["live"]["first_invoice"] = pick(live_x.body, "data.0.id") or ""
    both(
        "list_invoices", "Invoice.list starting_after the first page (auto_paging_iter)",
        lambda t, i: invoices(t, i, limit=1, starting_after=i["first_invoice"]),
        consumed=INVOICE_CONSUMED, equal=("object", "has_more", "data.0.status"),
    )
    both(
        "list_invoices", "Invoice.list status=paid",
        lambda t, i: invoices(t, i, status="paid"),
        consumed=INVOICE_CONSUMED, equal=("object", "has_more", "data.0.status"),
    )
    both(
        "list_invoices", "Invoice.list of an unknown customer (error)",
        lambda t, i: call(t, "GET", "/invoices", {"customer": "cus_PLABVERIFYmissing0000"}),
        error_fields=STRIPE_ERROR + ("error.param",),
    )

    portal = {"return_url": PORTAL_RETURN_URL}
    both(
        "create_billing_portal_session", "billing_portal.Session.create (session only)",
        lambda t, i: call(t, "POST", "/billing_portal/sessions",
                          {"customer": i["customer"], **portal}),
        consumed=("url",),
        equal=("object", "livemode", "return_url", "locale", "flow", "on_behalf_of",
               "customer_account", "after_expiration"),
    )
    both(
        "create_billing_portal_session", "billing_portal.Session.create without customer (error)",
        lambda t, i: call(t, "POST", "/billing_portal/sessions", portal),
        error_fields=STRIPE_ERROR + ("error.param", "error.message"),
    )
    both(
        "create_billing_portal_session",
        "billing_portal.Session.create for an unknown customer (error)",
        lambda t, i: call(t, "POST", "/billing_portal/sessions",
                          {"customer": "cus_PLABVERIFYmissing0000", **portal}),
        error_fields=STRIPE_ERROR + ("error.param",),
    )
    # Cleanup in Stripe only: the open invoice is voided (it would never be charged anyway).
    if ids["live"].get("invoice-open"):
        call(live, "POST", f"/invoices/{ids['live']['invoice-open']}/void")


# -- Channex ----------------------------------------------------------------------------------

CHANNEX_ERROR = ("errors.code", "errors.title")


def run_channex(env: dict[str, str], run_id: str, lab: Target, live: Target) -> list[Comparison]:
    """The whole Channex surface the Lab simulates (STA-51, extended by STA-54).

    Areas, in order: catalogues; group; property (Edit, Content, Settings); room types and
    rate plans; taxes and tax sets; policies; photos; webhooks; ARI; applications and message
    threads; channels (Booking.com test hotel probes, Channex Open Channel lifecycle, Vrbo and
    Airbnb); booking revisions; deletions. Every object written to staging is prefixed with
    ``PLAB-VERIFY-``, belongs to the run's own property and is deleted before the sweep.
    """
    guard_channex(env)
    key = env["CHANNEX_API_KEY"]
    results: list[Comparison] = []
    ids: dict[str, dict[str, str]] = {"lab": {}, "live": {}}
    created: list[tuple[str, str]] = []  # live objects to delete, in creation order
    title = f"{PREFIX}{run_id}"
    day = date.today() + timedelta(days=60)
    first, last = day.isoformat(), (day + timedelta(days=2)).isoformat()

    def call(target: Target, method: str, path: str, body: Any = None) -> Exchange:
        headers = {"user-api-key": key if target.name == "live" else "synthetic"}
        return target.request(method, path, headers=headers, json_body=body)

    def both(operation: str, step: str, build: Callable[[Target, dict[str, str]], Exchange],
             **compare: Any) -> tuple[Exchange, Exchange]:
        lab_x = build(lab, ids["lab"])
        live_x = build(live, ids["live"])
        results.append(compare_json("channex", operation, step, lab_x, live_x, **compare))
        return lab_x, live_x

    def remember(name: str, lab_x: Exchange, live_x: Exchange, kind: str | None) -> None:
        ids["lab"][name] = str(pick(lab_x.body, "data.id")) if lab_x.body else ""
        live_id = pick(live_x.body, "data.id") if live_x.body else ...
        ids["live"][name] = "" if live_id in (..., None) else str(live_id)
        if kind and ids["live"][name]:
            created.append((kind, ids["live"][name]))

    def forget(kind: str, name: str) -> None:
        created[:] = [c for c in created if c != (kind, ids["live"].get(name))]

    def own_item(target: Target, collection: str, object_id: str) -> Exchange:
        """The list page shape with only the run's own item (staging lists the whole account)."""
        for number in range(1, CHANNEX_SWEEP_PAGES):
            listing = call(target, "GET",
                           f"{collection}?pagination[limit]=100&pagination[page]={number}")
            data = (listing.body or {}).get("data") if isinstance(listing.body, dict) else None
            if not isinstance(data, list):
                return listing
            mine = [item for item in data if item.get("id") == object_id]
            if mine or len(data) < 100:
                return Exchange(listing.status, {"data": mine, "meta": listing.body.get("meta")},
                                "")
        return Exchange(404, None, "")

    def note(operation: str, reason: str) -> None:
        results.append(Comparison("channex", operation, "-", "not_verified", notes=[reason]))

    unknown = str(uuid.uuid4())
    try:
        # -- Catalogues -------------------------------------------------------------------
        both("list_property_facilities", "GET /property_facilities",
             lambda t, i: call(t, "GET", "/property_facilities"),
             consumed=("data", "data.0.attributes.title"), equal=("meta.total",))
        both("list_property_facilities_options", "GET /property_facilities/options",
             lambda t, i: call(t, "GET", "/property_facilities/options"))
        both("list_room_facilities_options", "GET /room_facilities/options",
             lambda t, i: call(t, "GET", "/room_facilities/options"))
        both("list_room_facilities", "GET /room_facilities", 
             lambda t, i: call(t, "GET", "/room_facilities"), equal=("meta.total",))
        both("list_applications", "GET /applications",
             lambda t, i: call(t, "GET", "/applications"))
        both("list_channel_adapters", "GET /channels/list",
             lambda t, i: call(t, "GET", "/channels/list"))
        for code in ("BookingCom", "AirBNB", "VRBO"):
            both("get_channel_adapter", f"GET /channels/adapter?code={code}",
                 lambda t, i, code=code: call(t, "GET", f"/channels/adapter?code={code}"),
                 equal=("data.code", "data.mapping_mode", "data.kind"))
        both("get_channel_adapter", "GET /channels/adapter?code=HomeAway (unknown, error)",
             lambda t, i: call(t, "GET", "/channels/adapter?code=HomeAway"),
             error_fields=CHANNEX_ERROR)

        # -- Group --------------------------------------------------------------------------
        lab_x, live_x = both(
            "create_group", "POST /groups",
            lambda t, i: call(t, "POST", "/groups", {"group": {"title": title}}),
            consumed=("data.id",), equal=("data.type", "data.attributes.title"),
        )
        remember("group", lab_x, live_x, "groups")
        both("update_group", "PUT /groups/{id}",
             lambda t, i: call(t, "PUT", f"/groups/{i['group']}",
                               {"group": {"title": f"{title}-renamed"}}),
             equal=("data.type", "data.attributes.title"))
        both("get_group", "GET /groups/{id}",
             lambda t, i: call(t, "GET", f"/groups/{i['group']}"), equal=("data.type",))
        both("list_groups", "GET /groups (page shape, first item of the account)",
             lambda t, i: call(t, "GET", "/groups?pagination[limit]=1"),
             consumed=("data.0.id", "meta.total"),
             equal=("meta.limit", "meta.order_by", "meta.order_direction"))

        # -- Property: Edit, Content, Settings ------------------------------------------------
        property_payload = {
            "title": title, "currency": "GBP", "email": "plab-verify@example.invalid",
            "phone": "", "website": "https://example.com/plab-verify", "country": "IT",
            "state": "Toscana", "city": "Firenze", "address": "Via Sintetica 1",
            "zip_code": "50100", "timezone": "Europe/Rome", "property_type": "apartment",
            "facilities": [], "latitude": "43.7696", "longitude": "11.2558",
            "content": {"description": "Synthetic Provider Lab verification property",
                        "important_information": "Synthetic information",
                        "photos": [{"url": "https://example.com/plab-verify.jpg",
                                    "description": f"{title} photo", "author": "PLAB",
                                    "kind": "photo"}]},
            "settings": {"min_stay_type": "arrival", "max_day_advance": 365,
                         "cut_off_time": "00:00:00", "cut_off_days": 0, "state_length": 500,
                         "allow_availability_autoupdate_on_confirmation": True,
                         "allow_availability_autoupdate_on_modification": True,
                         "allow_availability_autoupdate_on_cancellation": True},
        }
        lab_x, live_x = both(
            "create_property", "POST /properties (all Edit, Content and Settings fields)",
            lambda t, i: call(t, "POST", "/properties",
                              {"property": {**property_payload, "group_id": i["group"]}}),
            consumed=("data.id", "data.attributes.content.photos.0.id"),
            equal=("data.type", "data.attributes.title", "data.attributes.currency",
                   "data.attributes.latitude", "data.attributes.property_category",
                   "data.attributes.min_stay_type", "data.attributes.settings.max_day_advance",
                   "data.attributes.content.important_information", "data.attributes.phone"),
        )
        remember("property", lab_x, live_x, "properties")
        both("add_property_to_group", "POST /groups/{group}/properties/{property} (already in)",
             lambda t, i: call(t, "POST", f"/groups/{i['group']}/properties/{i['property']}"),
             error_fields=("errors.code",))
        lab_x, live_x = both(
            "create_group", "POST /groups (second group of the run)",
            lambda t, i: call(t, "POST", "/groups", {"group": {"title": f"{title}-2"}}),
            consumed=("data.id",))
        remember("group_2", lab_x, live_x, "groups")
        both("add_property_to_group", "POST /groups/{group}/properties/{property}",
             lambda t, i: call(t, "POST", f"/groups/{i['group_2']}/properties/{i['property']}"),
             equal=("meta.message",))
        both("remove_property_from_group", "DELETE /groups/{group}/properties/{property}",
             lambda t, i: call(t, "DELETE",
                               f"/groups/{i['group_2']}/properties/{i['property']}"),
             equal=("meta.message",))
        both("remove_property_from_group", "DELETE /groups/{group}/properties/{property} again",
             lambda t, i: call(t, "DELETE",
                               f"/groups/{i['group_2']}/properties/{i['property']}"),
             error_fields=("errors.code",))
        both("delete_group", "DELETE /groups/{id} (second group, empty)",
             lambda t, i: call(t, "DELETE", f"/groups/{i['group_2']}"), equal=("meta.message",))
        forget("groups", "group_2")
        both("update_property", "PUT /properties/{id} (content and settings)",
             lambda t, i: call(t, "PUT", f"/properties/{i['property']}", {"property": {
                 "content": {"description": "updated"},
                 "settings": {"max_day_advance": 400}}}),
             equal=("data.type", "data.attributes.content.description",
                    "data.attributes.settings.max_day_advance"))
        both("get_property", "GET /properties/{id}",
             lambda t, i: call(t, "GET", f"/properties/{i['property']}"),
             consumed=("data.id", "data.attributes.title", "data.relationships.groups"),
             equal=("data.type",))
        both("list_properties", "GET /properties (page shape, first item of the account)",
             lambda t, i: call(t, "GET", "/properties?pagination[limit]=1"),
             consumed=("data", "data.0.id", "data.0.attributes.title", "meta.total"),
             equal=("meta.limit", "meta.order_by", "meta.order_direction"),
             ignore=("$.data[].attributes.content.photos",))
        both("list_properties", "GET /properties (own property found in the list)",
             lambda t, i: own_item(t, "/properties", i["property"]),
             consumed=("data.0.attributes.content.photos.0.id",))
        both("list_property_options", "GET /properties/options",
             lambda t, i: call(t, "GET", "/properties/options"))
        both("create_property", "POST /properties without title (validation error)",
             lambda t, i: call(t, "POST", "/properties", {"property": {"currency": "EUR"}}),
             error_fields=("errors.code", "errors.details"))

        # -- Room types and rate plans ------------------------------------------------------
        room = {"title": f"{title} room", "count_of_rooms": 2, "occ_adults": 2,
                "occ_children": 1, "occ_infants": 1, "default_occupancy": 2,
                "room_kind": "room", "content": {"description": "Synthetic room"}}
        lab_x, live_x = both(
            "create_room_type", "POST /room_types (full)",
            lambda t, i: call(t, "POST", "/room_types",
                              {"room_type": {**room, "property_id": i["property"]}}),
            consumed=("data.id",), equal=("data.type", "data.attributes.title",
                                          "data.attributes.room_kind"),
        )
        remember("room", lab_x, live_x, "room_types")
        both("update_room_type", "PUT /room_types/{id}",
             lambda t, i: call(t, "PUT", f"/room_types/{i['room']}",
                               {"room_type": {"title": f"{title} room 2"}}),
             equal=("data.type", "data.attributes.title"))
        both("get_room_type", "GET /room_types/{id}",
             lambda t, i: call(t, "GET", f"/room_types/{i['room']}"), equal=("data.type",))
        both("list_room_types", "GET /room_types?filter[property_id]",
             lambda t, i: call(t, "GET", f"/room_types?filter[property_id]={i['property']}"),
             equal=("meta.total", "meta.order_by"))
        both("list_room_type_options", "GET /room_types/options?filter[property_id]",
             lambda t, i: call(t, "GET",
                               f"/room_types/options?filter[property_id]={i['property']}"))
        both("create_room_type", "POST /room_types without attributes (validation error)",
             lambda t, i: call(t, "POST", "/room_types",
                               {"room_type": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        both("get_room_type", "GET /room_types/{unknown} (error)",
             lambda t, i: call(t, "GET", f"/room_types/{unknown}"), error_fields=CHANNEX_ERROR)

        rate_plan = {
            "title": f"{title} rate", "currency": "GBP", "sell_mode": "per_room",
            "rate_mode": "manual",
            "options": [{"occupancy": 2, "is_primary": True, "rate": 10000}],
            "cancellation_policy_logic": "free", "cancellation_policy_deadline": 0,
            "cancellation_policy_deadline_type": "hours",
            "cancellation_policy_mode": "no_charge", "cancellation_policy_penalty": "0",
            "guarantee_payment_policy": "none",
        }
        lab_x, live_x = both(
            "create_rate_plan", "POST /rate_plans (mapper.rate_plan_to_channex shape)",
            lambda t, i: call(t, "POST", "/rate_plans", {"rate_plan": {
                **rate_plan, "property_id": i["property"], "room_type_id": i["room"]}}),
            consumed=("data.id",),
            equal=("data.type", "data.attributes.title", "data.attributes.options.0.rate",
                   "data.attributes.stop_sell", "data.attributes.min_stay_arrival"),
        )
        remember("rate_plan", lab_x, live_x, "rate_plans")
        both("get_rate_plan", "GET /rate_plans/{id}",
             lambda t, i: call(t, "GET", f"/rate_plans/{i['rate_plan']}"),
             consumed=("data.id", "data.attributes.options"), equal=("data.type",))
        both("update_rate_plan", "PUT /rate_plans/{id} (price of the existing occupancy)",
             lambda t, i: call(t, "PUT", f"/rate_plans/{i['rate_plan']}", {"rate_plan": {
                 "options": [{"occupancy": 2, "is_primary": True, "rate": 12000}]}}),
             equal=("data.type", "data.attributes.options.0.rate"))
        both("list_rate_plans", "GET /rate_plans?filter[property_id]",
             lambda t, i: call(t, "GET", f"/rate_plans?filter[property_id]={i['property']}"),
             equal=("meta.total", "meta.order_by"))
        both("list_rate_plan_options", "GET /rate_plans/options?filter[property_id]",
             lambda t, i: call(t, "GET",
                               f"/rate_plans/options?filter[property_id]={i['property']}"),
             equal=("data.0.attributes.meal_type", "data.0.attributes.occupancy"))
        both("create_rate_plan", "POST /rate_plans without room type (validation error)",
             lambda t, i: call(t, "POST", "/rate_plans",
                               {"rate_plan": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        both("get_rate_plan", "GET /rate_plans/{unknown} (error)",
             lambda t, i: call(t, "GET", f"/rate_plans/{unknown}"), error_fields=CHANNEX_ERROR)

        # -- Taxes and tax sets --------------------------------------------------------------
        lab_x, live_x = both(
            "create_tax", "POST /taxes (IVA percent)",
            lambda t, i: call(t, "POST", "/taxes", {"tax": {
                "title": f"{title} IVA 10%", "property_id": i["property"], "rate": "10.00",
                "type": "tax", "logic": "percent", "is_inclusive": True}}),
            consumed=("data.id",), equal=("data.type", "data.attributes.rate",
                                          "data.attributes.currency"),
        )
        remember("tax", lab_x, live_x, None)
        lab_x, live_x = both(
            "create_tax", "POST /taxes (city tax per person per night)",
            lambda t, i: call(t, "POST", "/taxes", {"tax": {
                "title": f"{title} city tax", "property_id": i["property"], "rate": "2.00",
                "type": "city_tax", "logic": "per_person_per_night", "is_inclusive": False,
                "currency": "GBP"}}),
            consumed=("data.id",), equal=("data.attributes.type", "data.attributes.currency"),
        )
        remember("city_tax", lab_x, live_x, None)
        both("get_tax", "GET /taxes/{id}",
             lambda t, i: call(t, "GET", f"/taxes/{i['tax']}"), equal=("data.type",))
        both("list_taxes", "GET /taxes?filter[property_id]",
             lambda t, i: call(t, "GET", f"/taxes?filter[property_id]={i['property']}"),
             equal=("meta.total", "meta.order_by"))
        both("update_tax", "PUT /taxes/{id}",
             lambda t, i: call(t, "PUT", f"/taxes/{i['tax']}",
                               {"tax": {"title": f"{title} IVA 11%", "rate": "11.00"}}),
             equal=("data.attributes.rate", "data.attributes.title"))
        both("create_tax", "POST /taxes without attributes (validation error)",
             lambda t, i: call(t, "POST", "/taxes", {"tax": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        lab_x, live_x = both(
            "create_tax_set", "POST /tax_sets (with rate plan)",
            lambda t, i: call(t, "POST", "/tax_sets", {"tax_set": {
                "title": f"{title} IVA set", "property_id": i["property"], "currency": "GBP",
                "taxes": [{"id": i["tax"]}], "associated_rate_plan_ids": [i["rate_plan"]]}}),
            consumed=("data.id",), equal=("data.type", "data.attributes.taxes.0.title",
                                          "data.attributes.taxes.0.level"),
        )
        remember("tax_set", lab_x, live_x, None)
        both("get_tax_set", "GET /tax_sets/{id}",
             lambda t, i: call(t, "GET", f"/tax_sets/{i['tax_set']}"), equal=("data.type",))
        both("list_tax_sets", "GET /tax_sets?filter[property_id]",
             lambda t, i: call(t, "GET", f"/tax_sets?filter[property_id]={i['property']}"),
             consumed=("data",), equal=("meta.total",))
        both("update_tax_set", "PUT /tax_sets/{id}",
             lambda t, i: call(t, "PUT", f"/tax_sets/{i['tax_set']}",
                               {"tax_set": {"title": f"{title} IVA set 2"}}),
             equal=("data.attributes.title",))
        both("create_tax_set", "POST /tax_sets without attributes (validation error)",
             lambda t, i: call(t, "POST", "/tax_sets",
                               {"tax_set": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        both("delete_tax", "DELETE /taxes/{id} used by a tax set (refused)",
             lambda t, i: call(t, "DELETE", f"/taxes/{i['tax']}"),
             error_fields=("errors.code", "errors.details"))
        both("delete_tax", "DELETE /taxes/{id} (city tax)",
             lambda t, i: call(t, "DELETE", f"/taxes/{i['city_tax']}"), equal=("meta.message",))
        both("delete_tax_set", "DELETE /tax_sets/{id} default of the property (refused)",
             lambda t, i: call(t, "DELETE", f"/tax_sets/{i['tax_set']}"),
             error_fields=("errors.code", "errors.details"))

        # -- Policies --------------------------------------------------------------------------
        hotel_policy = {
            "title": f"{title} policy", "currency": "GBP", "is_adults_only": False,
            "checkin_from_time": "15:00", "checkin_to_time": "23:00",
            "checkout_from_time": "07:00", "checkout_to_time": "10:00",
            "internet_access_type": "wifi", "internet_access_cost": None,
            "internet_access_coverage": "entire_property", "parking_type": "none",
            "parking_reservation": "not_available", "parking_is_private": False,
            "pets_policy": "not_allowed", "pets_non_refundable_fee": "0.00",
            "pets_refundable_deposit": "0.00", "smoking_policy": "no_smoking",
            "max_count_of_guests": 2,
        }
        lab_x, live_x = both(
            "create_hotel_policy", "POST /hotel_policies (mapper.hotel_policy_to_channex)",
            lambda t, i: call(t, "POST", "/hotel_policies", {"hotel_policy": {
                **hotel_policy, "property_id": i["property"]}}),
            consumed=("data.id",), equal=("data.type", "data.attributes.pets_non_refundable_fee"),
        )
        remember("hotel_policy", lab_x, live_x, "hotel_policies")
        both("update_hotel_policy", "PUT /hotel_policies/{id}",
             lambda t, i: call(t, "PUT", f"/hotel_policies/{i['hotel_policy']}",
                               {"hotel_policy": {**hotel_policy, "property_id": i["property"],
                                                 "checkout_to_time": "11:00"}}),
             equal=("data.type", "data.attributes.checkout_to_time"))
        both("get_hotel_policy", "GET /hotel_policies/{id}",
             lambda t, i: call(t, "GET", f"/hotel_policies/{i['hotel_policy']}"),
             equal=("data.type",))
        both("list_hotel_policies", "GET /hotel_policies?filter[property_id]",
             lambda t, i: call(t, "GET", f"/hotel_policies?filter[property_id]={i['property']}"),
             equal=("meta.total",))
        both("create_hotel_policy", "POST /hotel_policies without attributes (validation error)",
             lambda t, i: call(t, "POST", "/hotel_policies",
                               {"hotel_policy": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        # mapper.cancellation_policy_to_channex always answers "policy_unsupported" on api
        # main, so the API sends none: this payload uses the values found on staging.
        cancellation = {
            "title": f"{title} cancellation", "cancellation_policy_logic": "deadline",
            "cancellation_policy_mode": "nights", "cancellation_policy_deadline": 48,
            "cancellation_policy_deadline_type": "hours", "cancellation_policy_penalty": 1,
            "guarantee_payment_policy": "none", "currency": "GBP",
        }
        lab_x, live_x = both(
            "create_cancellation_policy", "POST /cancellation_policies (first: property default)",
            lambda t, i: call(t, "POST", "/cancellation_policies", {"cancellation_policy": {
                **cancellation, "property_id": i["property"]}}),
            consumed=("data.id",),
            equal=("data.type", "data.attributes.cancellation_policy_penalty",
                   "data.attributes.non_show_policy",
                   "data.attributes.guarantee_collected_at_days"),
        )
        remember("cancellation_policy", lab_x, live_x, "cancellation_policies")
        both("update_cancellation_policy", "PUT /cancellation_policies/{id}",
             lambda t, i: call(t, "PUT", f"/cancellation_policies/{i['cancellation_policy']}",
                               {"cancellation_policy": {**cancellation,
                                                        "property_id": i["property"],
                                                        "title": f"{title} cancellation 2"}}),
             equal=("data.type",))
        both("get_cancellation_policy", "GET /cancellation_policies/{id}",
             lambda t, i: call(t, "GET", f"/cancellation_policies/{i['cancellation_policy']}"),
             equal=("data.type",))
        both("list_cancellation_policies", "GET /cancellation_policies?filter[property_id]",
             lambda t, i: call(t, "GET",
                               f"/cancellation_policies?filter[property_id]={i['property']}"),
             equal=("meta.total",))
        both("create_cancellation_policy", "POST /cancellation_policies without attributes",
             lambda t, i: call(t, "POST", "/cancellation_policies",
                               {"cancellation_policy": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        both("get_property", "GET /properties/{id} after policies and tax set",
             lambda t, i: call(t, "GET", f"/properties/{i['property']}"),
             consumed=("data.attributes.default_tax_set_id",
                       "data.attributes.default_cancellation_policy_id",
                       "data.relationships.tax_sets.data.0.attributes.title",
                       "data.relationships.hotel_policies.data.0.id"),
             equal=("data.attributes.hotel_policy_id",))
        both("get_rate_plan", "GET /rate_plans/{id} after tax set and cancellation policy",
             lambda t, i: call(t, "GET", f"/rate_plans/{i['rate_plan']}"),
             consumed=("data.attributes.tax_set_id", "data.attributes.cancellation_policy_id"))

        # -- Photos ----------------------------------------------------------------------------
        lab_x, live_x = both(
            "create_photo", "POST /photos (room type photo)",
            lambda t, i: call(t, "POST", "/photos", {"photo": {
                "property_id": i["property"], "room_type_id": i["room"],
                "url": "https://example.com/plab-verify-room.jpg",
                "description": f"{title} room photo", "author": "PLAB", "kind": "photo"}}),
            consumed=("data.id",), equal=("data.type", "data.attributes.position"),
        )
        remember("photo", lab_x, live_x, None)
        both("get_photo", "GET /photos/{id}",
             lambda t, i: call(t, "GET", f"/photos/{i['photo']}"), equal=("data.type",))
        both("list_photos", "GET /photos?filter[property_id]",
             lambda t, i: call(t, "GET", f"/photos?filter[property_id]={i['property']}"),
             equal=("meta.total", "meta.order_by"))
        both("update_photo", "PUT /photos/{id}",
             lambda t, i: call(t, "PUT", f"/photos/{i['photo']}",
                               {"photo": {"description": f"{title} photo 2"}}),
             equal=("data.attributes.description",))
        both("create_photo", "POST /photos without url (error)",
             lambda t, i: call(t, "POST", "/photos", {"photo": {"property_id": i["property"]}}),
             error_fields=("errors.code", "errors.details"))
        both("get_room_type", "GET /room_types/{id} with its photo",
             lambda t, i: call(t, "GET", f"/room_types/{i['room']}"),
             consumed=("data.attributes.content.photos.0.id",))
        both("delete_photo", "DELETE /photos/{id}",
             lambda t, i: call(t, "DELETE", f"/photos/{i['photo']}"), equal=("meta.message",))

        # -- Webhooks (reserved destination only) -------------------------------------------
        webhook = {"callback_url": WEBHOOK_URL, "event_mask": "booking;message",
                   "request_params": {}, "headers": {}, "is_active": False, "send_data": True}
        both("create_webhook", "POST /webhooks with invalid events (validation error)",
             lambda t, i: call(t, "POST", "/webhooks", {"webhook": {
                 **webhook, "property_id": i["property"], "event_mask": "booking,message"}}),
             error_fields=("errors.code", "errors.details"))
        both("create_webhook", "POST /webhooks with an invalid callback_url",
             lambda t, i: call(t, "POST", "/webhooks", {"webhook": {
                 **webhook, "property_id": i["property"], "callback_url": "not a url"}}),
             error_fields=("errors.code", "errors.details"))
        lab_x, live_x = both(
            "create_webhook", "POST /webhooks (inactive, https://example.com/plab-verify)",
            lambda t, i: call(t, "POST", "/webhooks",
                              {"webhook": {**webhook, "property_id": i["property"]}}),
            consumed=("data.id",),
            equal=("data.type", "data.attributes.event_mask", "data.attributes.is_active"),
        )
        remember("webhook", lab_x, live_x, "webhooks")
        both("get_webhook", "GET /webhooks/{id}",
             lambda t, i: call(t, "GET", f"/webhooks/{i['webhook']}"), equal=("data.type",))
        both("list_webhooks", "GET /webhooks?filter[property_id]",
             lambda t, i: call(t, "GET", f"/webhooks?filter[property_id]={i['property']}"),
             equal=("meta.total", "meta.order_by", "meta.order_direction"))
        both("update_webhook", "PUT /webhooks/{id}",
             lambda t, i: call(t, "PUT", f"/webhooks/{i['webhook']}",
                               {"webhook": {"event_mask": "booking_new;ari"}}),
             equal=("data.attributes.event_mask",))
        both("update_webhook", "PUT /webhooks/{id} with an unknown event (validation error)",
             lambda t, i: call(t, "PUT", f"/webhooks/{i['webhook']}",
                               {"webhook": {"event_mask": "nope"}}),
             error_fields=("errors.code", "errors.details"))
        both("delete_webhook", "DELETE /webhooks/{id}",
             lambda t, i: call(t, "DELETE", f"/webhooks/{i['webhook']}"), equal=("meta.message",))
        forget("webhooks", "webhook")
        both("delete_webhook", "DELETE /webhooks/{id} again (error)",
             lambda t, i: call(t, "DELETE", f"/webhooks/{i['webhook']}"),
             error_fields=CHANNEX_ERROR)

        # -- ARI ---------------------------------------------------------------------------------
        window = f"filter[date][gte]={first}&filter[date][lte]={last}"
        both("push_availability", "POST /availability (date range)",
             lambda t, i: call(t, "POST", "/availability", {"values": [{
                 "property_id": i["property"], "room_type_id": i["room"],
                 "date_from": first, "date_to": last, "availability": 1}]}),
             equal=("meta",))
        both("push_availability", "POST /availability with negative availability (warning)",
             lambda t, i: call(t, "POST", "/availability", {"values": [{
                 "property_id": i["property"], "room_type_id": i["room"],
                 "date_from": first, "date_to": last, "availability": -1}]}),
             equal=("data", "meta.warnings.0.warning"))
        both("push_availability", "POST /availability without dates (warning)",
             lambda t, i: call(t, "POST", "/availability", {"values": [{
                 "property_id": i["property"], "room_type_id": i["room"], "availability": 1}]}),
             equal=("data", "meta.warnings.0.warning"))
        both("push_restrictions", "POST /restrictions (rate in minor units, min stay)",
             lambda t, i: call(t, "POST", "/restrictions", {"values": [{
                 "property_id": i["property"], "rate_plan_id": i["rate_plan"],
                 "date_from": first, "date_to": last, "rate": 11000, "min_stay_arrival": 2,
                 "stop_sell": False, "closed_to_arrival": False}]}),
             equal=("meta",))
        both("push_restrictions", "POST /restrictions (single date, decimal rate)",
             lambda t, i: call(t, "POST", "/restrictions", {"values": [{
                 "property_id": i["property"], "rate_plan_id": i["rate_plan"],
                 "date": first, "rate": "120.50"}]}), equal=("meta",))
        both("push_restrictions", "POST /restrictions with min_stay_arrival -3 (warning)",
             lambda t, i: call(t, "POST", "/restrictions", {"values": [{
                 "property_id": i["property"], "rate_plan_id": i["rate_plan"],
                 "date_from": first, "date_to": last, "min_stay_arrival": -3}]}),
             equal=("data", "meta.warnings.0.warning"))
        both("get_availability", "GET /availability?filter[property_id]&date range",
             lambda t, i: call(t, "GET",
                               f"/availability?filter[property_id]={i['property']}&{window}"),
             normalized=("data",))
        both("get_availability", "GET /availability without date (error)",
             lambda t, i: call(t, "GET", f"/availability?filter[property_id]={i['property']}"),
             error_fields=("errors.code", "errors.details"))
        names = ",".join(RESTRICTION_NAMES)
        both("get_restrictions", "GET /restrictions (every restriction, date range)",
             lambda t, i: call(t, "GET", (f"/restrictions?filter[property_id]={i['property']}"
                                          f"&{window}&filter[restrictions]={names}")),
             normalized=("data",))
        both("get_restrictions", "GET /restrictions?filter[restrictions]=rate (single date)",
             lambda t, i: call(t, "GET", (f"/restrictions?filter[property_id]={i['property']}"
                                          f"&filter[date]={first}&filter[restrictions]=rate")),
             normalized=("data",))
        both("get_restrictions", "GET /restrictions without names (error)",
             lambda t, i: call(t, "GET",
                               f"/restrictions?filter[property_id]={i['property']}&{window}"),
             error_fields=("errors.code", "errors.details"))

        # -- Applications and messages ----------------------------------------------------------
        threads = ("/message_threads?filter[property_id]={}"
                   "&pagination[page]=1&pagination[limit]=10")
        lab_x, live_x = both(
            "list_message_threads", "GET /message_threads before installing Messages",
            lambda t, i: call(t, "GET", threads.format(i["property"])),
        )
        if live_x.status == 200 and lab_x.status == 403:
            results[-1] = Comparison(
                "channex", "list_message_threads", results[-1].step, "not_verified",
                lab_x.status, live_x.status,
                notes=["staging answers 200: the account already has Messages installed on a "
                       "property that is not ours; the Lab answers 403 because its account has "
                       "none (STA-51 measured 403 when staging had none either)"])
        lab_x, live_x = both(
            "install_application", "POST /applications/install channex_messages (own property)",
            lambda t, i: call(t, "POST", "/applications/install", {"application_installation": {
                "property_id": i["property"], "application_code": "channex_messages"}}),
            consumed=("data.id",),
            equal=("data.type", "data.attributes.application_code", "data.attributes.is_active"),
        )
        remember("installation", lab_x, live_x, "app_installations")
        both("install_application", "POST /applications/install twice (validation error)",
             lambda t, i: call(t, "POST", "/applications/install", {"application_installation": {
                 "property_id": i["property"], "application_code": "channex_messages"}}),
             error_fields=("errors.code", "errors.details"))
        both("install_application", "POST /applications/install unknown code (error)",
             lambda t, i: call(t, "POST", "/applications/install", {"application_installation": {
                 "property_id": i["property"], "application_code": "plab_verify_unknown"}}),
             error_fields=CHANNEX_ERROR)
        both("list_installed_applications", "GET /applications/installed",
             lambda t, i: call(t, "GET", "/applications/installed"),
             consumed=("data.0.attributes.application_code",))
        both("list_message_threads", "GET /message_threads (own property, Messages installed)",
             lambda t, i: call(t, "GET", threads.format(i["property"])),
             consumed=("data", "meta"), equal=("meta",))
        for operation, method, suffix, body in (
            ("get_message_thread", "GET", "", None),
            ("list_thread_messages", "GET", "/messages?pagination[page]=1&pagination[limit]=20",
             None),
            ("send_message", "POST", "/messages", {"message": {"message": f"{PREFIX}test"}}),
            ("close_thread", "POST", "/close", None),
            ("mark_no_reply", "POST", "/no_reply_needed", None),
        ):
            both(operation, f"{method} /message_threads/{{unknown}}{suffix.split('?')[0]} (error)",
                 lambda t, i, m=method, s=suffix, b=body: call(
                     t, m, f"/message_threads/{unknown}{s}", b),
                 error_fields=CHANNEX_ERROR)
        both("uninstall_application", "DELETE /applications/{id}/uninstall",
             lambda t, i: call(t, "DELETE", f"/applications/{i['installation']}/uninstall"),
             equal=("meta.message",))
        forget("app_installations", "installation")
        both("uninstall_application", "DELETE /applications/{id}/uninstall again (error)",
             lambda t, i: call(t, "DELETE", f"/applications/{i['installation']}/uninstall"),
             error_fields=CHANNEX_ERROR)

        # -- Channels -------------------------------------------------------------------------
        test_hotel = {"channel": "BookingCom", "settings": {"hotel_id": STAGING_TEST_HOTEL}}
        both("test_channel_connection", "POST /channels/test_connection (Channex test hotel)",
             lambda t, i: call(t, "POST", "/channels/test_connection", test_hotel),
             equal=("data",))
        both("test_channel_connection", "POST /channels/test_connection without hotel_id",
             lambda t, i: call(t, "POST", "/channels/test_connection",
                               {"channel": "BookingCom", "settings": {}}),
             error_fields=("errors.code", "errors.details"))
        both("test_channel_connection", "POST /channels/test_connection unknown adapter",
             lambda t, i: call(t, "POST", "/channels/test_connection",
                               {"channel": "PlabVerifyUnknown", "settings": {"hotel_id": "1"}}),
             equal=("data",))
        both("channel_mapping_details", "POST /channels/mapping_details (Channex test hotel)",
             lambda t, i: call(t, "POST", "/channels/mapping_details", test_hotel),
             equal=("data.pricing_type", "data.rooms.0.id", "data.rooms.0.rates.0.id"))
        both("channel_connection_details", "POST /channels/connection_details (test hotel)",
             lambda t, i: call(t, "POST", "/channels/connection_details", test_hotel),
             equal=("data.attributes.currency", "data.attributes.connection_status"))
        bdc = {"channel": "BookingCom", "title": f"{title} Booking.com",
               "settings": {"hotel_id": STAGING_TEST_HOTEL}}

        def bdc_channel(i: dict[str, str]) -> dict[str, Any]:
            return {"channel": {**bdc, "group_id": i["group"], "properties": [i["property"]],
                                "rate_plans": [{"rate_plan_id": i["rate_plan"], "settings": {
                                    "room_type_code": 586818903, "rate_plan_code": 16385046,
                                    "occupancy": 2, "pricing_type": "Standard",
                                    "primary_occ": True, "readonly": False}}]}}

        lab_first = call(lab, "POST", "/channels", bdc_channel(ids["lab"]))
        live_x = call(live, "POST", "/channels", bdc_channel(ids["live"]))
        if live_x.status in (200, 201):
            # The test hotel was free: never activated, removed straight away.
            live_bdc = str(pick(live_x.body, "data.id"))
            created.append(("channels", live_bdc))
            results.append(compare_json("channex", "create_channel",
                                        "POST /channels on the Channex test hotel",
                                        lab_first, live_x, equal=("data.type",)))
            if call(live, "DELETE", f"/channels/{live_bdc}").status == 200:
                created.remove(("channels", live_bdc))
        else:
            # Staging's test hotels are shared and normally taken: compare the Lab's answer to
            # a second connection of the same hotel with staging's refusal.
            lab_again = call(lab, "POST", "/channels", bdc_channel(ids["lab"]))
            results.append(compare_json(
                "channex", "create_channel",
                "POST /channels on the Channex test hotel (taken: duplicate error)",
                lab_again, live_x, error_fields=("errors.code", "errors.details")))
        lab_bdc = str(pick(lab_first.body, "data.id"))
        call(lab, "DELETE", f"/channels/{lab_bdc}")

        open_channel = {
            "channel": "OpenChannel", "title": f"{title} Open Channel",
            "settings": {"endpoint": WEBHOOK_URL, "api_key": "plab-verify-synthetic",
                         "hotel_code": f"{PREFIX}HOTEL"},
        }

        def oc_rate_plans(i: dict[str, str], code: str = "PLAB-RATE") -> list[dict[str, Any]]:
            return [{"rate_plan_id": i["rate_plan"], "settings": {
                "room_type_code": "PLAB-ROOM", "rate_plan_code": code, "occupancy": 2,
                "pricing_type": "Standard", "primary_occ": True, "readonly": False}}]

        both("create_channel", "POST /channels without group (error)",
             lambda t, i: call(t, "POST", "/channels", {"channel": {"channel": "OpenChannel"}}),
             error_fields=("errors.code", "errors.details"))
        both("create_channel", "POST /channels Vrbo through the API (refused)",
             lambda t, i: call(t, "POST", "/channels", {"channel": {
                 "channel": "VRBO", "group_id": i["group"], "title": f"{title} Vrbo",
                 "properties": [i["property"]], "settings": {}}}),
             error_fields=("errors.code", "errors.details"))
        lab_x, live_x = both(
            "create_channel", "POST /channels Open Channel (reserved endpoint, mapped)",
            lambda t, i: call(t, "POST", "/channels", {"channel": {
                **open_channel, "group_id": i["group"], "properties": [i["property"]],
                "rate_plans": oc_rate_plans(i)}}),
            consumed=("data.id",),
            equal=("data.type", "data.attributes.is_active", "data.attributes.actions",
                   "data.attributes.channel"),
        )
        remember("channel", lab_x, live_x, "channels")
        both("get_channel", "GET /channels/{id}",
             lambda t, i: call(t, "GET", f"/channels/{i['channel']}"),
             consumed=("data.relationships.known_mappings",), equal=("data.type",))
        both("list_channels", "GET /channels?filter[property_id] (own property)",
             lambda t, i: call(t, "GET", f"/channels?filter[property_id]={i['property']}"),
             equal=("meta.total", "meta.order_by"))
        both("update_channel", "PUT /channels/{id} (title)",
             lambda t, i: call(t, "PUT", f"/channels/{i['channel']}",
                               {"channel": {"title": f"{title} Open Channel 2"}}),
             equal=("data.attributes.title",))
        both("update_channel", "PUT /channels/{id} (mapping)",
             lambda t, i: call(t, "PUT", f"/channels/{i['channel']}",
                               {"channel": {"rate_plans": oc_rate_plans(i, "PLAB-RATE-2")}}),
             equal=("data.attributes.rate_plans.0.settings.rate_plan_code",))
        both("update_channel", "PUT /channels/{id} with an unknown group (validation error)",
             lambda t, i: call(t, "PUT", f"/channels/{i['channel']}",
                               {"channel": {"group_id": unknown}}),
             error_fields=("errors.code", "errors.details"))
        both("check_channel_readiness", "POST /channels/{id}/check_readiness",
             lambda t, i: call(t, "POST", f"/channels/{i['channel']}/check_readiness"),
             equal=("meta.message",))
        both("activate_channel", "POST /channels/{id}/activate (synthetic endpoint refused)",
             lambda t, i: call(t, "POST", f"/channels/{i['channel']}/activate"),
             equal=("errors",))
        both("update_channel", "PUT /channels/{id} (mapping removed)",
             lambda t, i: call(t, "PUT", f"/channels/{i['channel']}",
                               {"channel": {"rate_plans": []}}),
             equal=("data.attributes.rate_plans",))
        both("activate_channel", "POST /channels/{id}/activate without mapping (not ready)",
             lambda t, i: call(t, "POST", f"/channels/{i['channel']}/activate"),
             error_fields=("errors.code", "errors.details"))
        both("deactivate_channel", "POST /channels/{id}/deactivate",
             lambda t, i: call(t, "POST", f"/channels/{i['channel']}/deactivate"),
             equal=("meta.message",))
        both("delete_channel", "DELETE /channels/{id}",
             lambda t, i: call(t, "DELETE", f"/channels/{i['channel']}"), equal=("meta.message",))
        forget("channels", "channel")
        both("get_channel", "GET /channels/{id} after deletion (error)",
             lambda t, i: call(t, "GET", f"/channels/{i['channel']}"), error_fields=CHANNEX_ERROR)
        both("delete_channel", "DELETE /channels/{id} again (error)",
             lambda t, i: call(t, "DELETE", f"/channels/{i['channel']}"),
             error_fields=CHANNEX_ERROR)
        both("activate_channel", "POST /channels/{unknown}/activate (error)",
             lambda t, i: call(t, "POST", f"/channels/{unknown}/activate"),
             error_fields=CHANNEX_ERROR)
        lab_x, live_x = both(
            "create_channel", "POST /channels Airbnb without authorization (empty, inactive)",
            lambda t, i: call(t, "POST", "/channels", {"channel": {
                "channel": "AirBNB", "group_id": i["group"], "title": f"{title} Airbnb",
                "properties": [i["property"]], "settings": {}}}),
            consumed=("data.id",), equal=("data.attributes.actions", "data.attributes.is_active"),
        )
        remember("airbnb", lab_x, live_x, "channels")
        both("delete_channel", "DELETE /channels/{id} (Airbnb)",
             lambda t, i: call(t, "DELETE", f"/channels/{i['airbnb']}"), equal=("meta.message",))
        forget("channels", "airbnb")
        both("airbnb_connection_link", "POST /meta/airbnb/connection_link (own group/property)",
             lambda t, i: call(t, "POST", "/meta/airbnb/connection_link", {"connection_link": {
                 "group_id": i["group"], "properties": [i["property"]],
                 "redirect_uri": "https://plab-verify.example.invalid/ok",
                 "failure_redirect_uri": "https://plab-verify.example.invalid/ko",
             }}))

        # -- Booking revisions, token, authentication -----------------------------------------
        both("booking_revision_feed", "GET /booking_revisions/feed (own property, empty)",
             lambda t, i: call(t, "GET",
                               f"/booking_revisions/feed?filter[property_id]={i['property']}"),
             consumed=("data", "meta"))
        both("get_booking_revision", "GET /booking_revisions/{unknown} (error)",
             lambda t, i: call(t, "GET", f"/booking_revisions/{unknown}"),
             error_fields=CHANNEX_ERROR)
        both("create_one_time_token", "POST /auth/one_time_token (own property)",
             lambda t, i: call(t, "POST", "/auth/one_time_token", {"one_time_token": {
                 "property_id": i["property"], "group_id": i["group"],
                 "username": "plab-verify"}}))
        both("list_properties", "request without user-api-key (error)",
             lambda t, i: Target.request(t, "GET", "/properties"))

        # -- Deletions ------------------------------------------------------------------------
        both("delete_hotel_policy", "DELETE /hotel_policies/{id}",
             lambda t, i: call(t, "DELETE", f"/hotel_policies/{i['hotel_policy']}"),
             equal=("meta.message",))
        forget("hotel_policies", "hotel_policy")
        both("delete_cancellation_policy", "DELETE /cancellation_policies/{id} (default)",
             lambda t, i: call(t, "DELETE",
                               f"/cancellation_policies/{i['cancellation_policy']}"),
             equal=("meta.message",))
        forget("cancellation_policies", "cancellation_policy")
        lab_x, live_x = both(
            "create_rate_plan", "POST /rate_plans (second plan, deleted on its own)",
            lambda t, i: call(t, "POST", "/rate_plans", {"rate_plan": {
                **rate_plan, "title": f"{title} rate 2", "property_id": i["property"],
                "room_type_id": i["room"]}}),
            consumed=("data.id", "data.attributes.tax_set_id",
                      "data.attributes.cancellation_policy_id"),
        )
        remember("rate_plan_2", lab_x, live_x, "rate_plans")
        both("delete_rate_plan", "DELETE /rate_plans/{id}",
             lambda t, i: call(t, "DELETE", f"/rate_plans/{i['rate_plan_2']}"),
             equal=("meta.message",))
        forget("rate_plans", "rate_plan_2")
        both("delete_room_type", "DELETE /room_types/{id} (takes its rate plans)",
             lambda t, i: call(t, "DELETE", f"/room_types/{i['room']}"), equal=("meta.message",))
        forget("room_types", "room")
        forget("rate_plans", "rate_plan")
        def settled(t: Target, i: dict[str, str]) -> Exchange:
            # Staging removes the room's rate plans asynchronously, with a delay that varied
            # from under 5 s to over 60 s on 2026-12-23; the Lab removes them at once.
            for _ in range(12):
                answer = call(t, "GET", f"/rate_plans/{i['rate_plan']}")
                if answer.status != 200 or t.name == "lab":
                    return answer
                time.sleep(5)
            return answer

        lab_x, live_x = both(
            "get_rate_plan", "GET /rate_plans/{id} of the deleted room (error, once settled)",
            settled, error_fields=CHANNEX_ERROR)
        if live_x.status == 200:
            results[-1] = Comparison(
                "channex", "delete_room_type", results[-1].step, "not_verified",
                lab_x.status, live_x.status,
                notes=["staging still served the room's rate plan 60 s after deleting the room "
                       "(asynchronous removal); the Lab removes it at once"])
        both("delete_property", "DELETE /properties/{id}",
             lambda t, i: call(t, "DELETE", f"/properties/{i['property']}"),
             equal=("meta.message",))
        forget("properties", "property")
        both("get_property", "GET /properties/{id} after deletion (error)",
             lambda t, i: call(t, "GET", f"/properties/{i['property']}"),
             error_fields=CHANNEX_ERROR)
        both("get_tax_set", "GET /tax_sets/{id} removed with the property (forbidden)",
             lambda t, i: call(t, "GET", f"/tax_sets/{i['tax_set']}"), error_fields=CHANNEX_ERROR)
        both("delete_property", "DELETE /properties/{unknown} (error)",
             lambda t, i: call(t, "DELETE", f"/properties/{unknown}"), error_fields=CHANNEX_ERROR)
        both("delete_group", "DELETE /groups/{id}",
             lambda t, i: call(t, "DELETE", f"/groups/{i['group']}"), equal=("meta.message",))
        forget("groups", "group")
        both("delete_group", "DELETE /groups/{id} again (error)",
             lambda t, i: call(t, "DELETE", f"/groups/{i['group']}"), error_fields=CHANNEX_ERROR)
    finally:
        cleanup_notes = channex_cleanup(live, key, created)
        results.append(Comparison("channex", "cleanup", "delete PLAB-VERIFY- objects",
                                  "match" if not cleanup_notes else "differs",
                                  differences=cleanup_notes))

    for operation, reason in CHANNEX_NOT_VERIFIED:
        note(operation, reason)
    return results


WEBHOOK_URL = "https://example.com/plab-verify"
STAGING_TEST_HOTEL = "5868189"
RESTRICTION_NAMES = ("rate", "min_stay_arrival", "min_stay_through", "max_stay",
                     "closed_to_arrival", "closed_to_departure", "stop_sell", "availability",
                     "availability_offset", "max_availability")
#: Operations the Lab simulates that this run cannot compare, with the reason.
CHANNEX_NOT_VERIFIED = (
    ("send_message", "only the 404 on an unknown thread: threads come only from OTA bookings "
                     "or inquiries, and no OTA test channel could be connected (see "
                     "activate_channel)"),
    ("close_thread", "only the 404 on an unknown thread (no thread owned by the verification)"),
    ("mark_no_reply", "only the 404 on an unknown thread (no thread owned by the verification)"),
    ("ack_booking_revision", "no booking revision owned by the verification; acking existing "
                             "revisions would change staging state"),
    ("activate_channel", "successful activation not verified: every Booking.com test hotel "
                         "Channex publishes was already connected by other staging users, and "
                         "Open Channel refuses a synthetic endpoint (invalid_credentials). "
                         "Needs an OTA test account from Channex"),
    ("airbnb_listings", "needs an authorised Airbnb account: Channex has no Airbnb test "
                        "account (docs guides/test-accounts-for-airbnb uses real hosts)"),
    ("map_airbnb_listing", "needs an authorised Airbnb account (see airbnb_listings)"),
    ("vrbo_channel", "Vrbo is created only in the Channex iframe with a real Vrbo login: not "
                     "verified, needs a Vrbo test account from Channex"),
)


#: Deletion order. Taxes and tax sets are not deleted one by one: a tax set used as the
#: property's default refuses deletion (422) and, once the property is deleted, both go with it
#: (a later DELETE answers 403). Photos and app installations go with the property too.
#: Measured on staging on 2026-12-23.
CHANNEX_DELETE_ORDER = ("channels", "webhooks", "app_installations", "rate_plans",
                        "cancellation_policies", "hotel_policies", "room_types", "properties",
                        "groups")
CHANNEX_SWEEP = ("properties", "groups", "room_types", "rate_plans", "taxes", "tax_sets",
                 "hotel_policies", "cancellation_policies", "channels", "webhooks")
#: Groups are many on the shared staging account (about 16,000): the sweep reads every page.
CHANNEX_SWEEP_PAGES = 400
#: Sweep rounds, one minute apart, before a leftover is reported.
CHANNEX_SWEEP_ROUNDS = 5


class SweepIncomplete(RuntimeError):
    """A listing could not be read to the end: the sweep cannot claim staging is clean."""


def channex_list(live: Target, headers: dict[str, str], kind: str) -> list[dict[str, Any]]:
    """Every item of a collection. Throttled pages (429) are retried; a listing that still
    stops short of ``meta.total`` raises :class:`SweepIncomplete`."""
    items: list[dict[str, Any]] = []
    total: int | None = None
    for page in range(1, CHANNEX_SWEEP_PAGES):
        for attempt in range(6):
            try:
                listing = live.request(
                    "GET", f"/{kind}?pagination[limit]=100&pagination[page]={page}",
                    headers=headers)
            except Exception as error:  # network hiccup: wait and retry, never bypass
                listing = Exchange(0, None, type(error).__name__)
            if listing.status == 200:
                break
            time.sleep(10 * (attempt + 1))
        body = listing.body if isinstance(listing.body, dict) else {}
        data = body.get("data")
        if listing.status != 200 or not isinstance(data, list):
            raise SweepIncomplete(f"GET /{kind} page {page}: {listing.status}")
        total = (body.get("meta") or {}).get("total", total)
        items.extend(data)
        if len(data) < 100:
            break
    if total is not None and len(items) < total:
        raise SweepIncomplete(f"GET /{kind}: read {len(items)} of {total}")
    return items


def is_verification_object(item: dict[str, Any]) -> bool:
    return (str(pick(item, "attributes.title")).startswith(PREFIX)
            or pick(item, "attributes.callback_url") == WEBHOOK_URL)


def delete_path(kind: str, object_id: str) -> str:
    if kind == "app_installations":
        return f"/applications/{object_id}/uninstall"
    return f"/{kind}/{object_id}"


def channex_cleanup(live: Target, key: str, created: list[tuple[str, str]]) -> list[str]:
    """Delete the objects of this run, then sweep every ``PLAB-VERIFY-`` leftover (all pages).

    Returns the problems found (an empty list means staging holds no verification object)."""
    headers = {"user-api-key": key}
    problems: list[str] = []
    for kind in CHANNEX_DELETE_ORDER:
        for created_kind, object_id in created:
            if created_kind != kind:
                continue
            response = live.request("DELETE", delete_path(kind, object_id), headers=headers)
            if response.status not in (200, 204, 404):
                problems.append(f"DELETE /{kind}/<id>: {response.status} "
                                f"{redact(response.text)[:200]}")
    leftovers: dict[str, list[dict[str, Any]]] = {}
    # Staging removes a deleted property's children asynchronously (taxes and tax sets stayed
    # listed for minutes on 2026-12-23): re-check for a while before reporting a leftover.
    for attempt in range(CHANNEX_SWEEP_ROUNDS):
        try:
            leftovers = {
                kind: [i for i in channex_list(live, headers, kind) if is_verification_object(i)]
                for kind in CHANNEX_SWEEP
            }
        except SweepIncomplete as error:
            problems.append(f"sweep incomplete, staging not proven clean: {error}")
            return problems
        leftovers = {kind: items for kind, items in leftovers.items() if items}
        if not leftovers or attempt == CHANNEX_SWEEP_ROUNDS - 1:
            break
        for kind in CHANNEX_DELETE_ORDER:
            for item in leftovers.get(kind, []):
                live.request("DELETE", delete_path(kind, item["id"]), headers=headers)
        time.sleep(60)
    for kind, items in leftovers.items():
        problems.append(f"{len(items)} {kind} with prefix {PREFIX} still on staging")
    return problems


# -- Alloggiati -------------------------------------------------------------------------------

SOAP11 = "http://schemas.xmlsoap.org/soap/envelope/"


def alloggiati_envelope(operation: str, fields: dict[str, Any]) -> str:
    guard_alloggiati_operation(operation)

    def render(name: str, value: Any) -> str:
        if isinstance(value, list):
            inner = "".join(f"<a:string>{escape(v)}</a:string>" for v in value)
            return f"<a:{name}>{inner}</a:{name}>"
        return f"<a:{name}>{escape(str(value))}</a:{name}>"

    body = "".join(render(name, value) for name, value in fields.items())
    return (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<soap:Envelope xmlns:soap="{SOAP11}" xmlns:a="AlloggiatiService">'
        f"<soap:Body><a:{operation}>{body}</a:{operation}></soap:Body></soap:Envelope>"
    )


def escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def synthetic_record(arrival: date, *, surname: str = "PLABVERIFY", length: int = 168) -> str:
    """One invented foreign guest (type 16, passport), official 168-character layout."""
    record = "".join((
        "16", arrival.strftime("%d/%m/%Y"), "01", surname.ljust(50), "SINTETICO".ljust(30),
        "1", "01/01/1990", " " * 9, "  ", "100000216", "100000216", "PASOR",
        "PLAB0000001".ljust(20), "100000216",
    ))
    assert len(record) == 168, len(record)
    return record[:length]


def run_alloggiati(
    env: dict[str, str], run_id: str, lab: Target, live: Target
) -> list[Comparison]:
    user, password, wskey = (env["ALLOGGIATI_UTENTE"], env["ALLOGGIATI_PASSWORD"],
                             env["ALLOGGIATI_WSKEY"])
    secrets = [user, password, wskey]
    results: list[Comparison] = []
    tokens: dict[str, str] = {}

    def call(target: Target, operation: str, fields: dict[str, Any]) -> Exchange:
        envelope = alloggiati_envelope(operation, fields)  # guard: allowed operations only
        return target.request("POST", "", headers={
            "content-type": "text/xml; charset=utf-8",
            "soapaction": f'"AlloggiatiService/{operation}"',
        }, content=envelope.encode("utf-8"))

    def both(operation: str, step: str, fields: Callable[[str], dict[str, Any]],
             equal: tuple[str, ...] = ()) -> tuple[Exchange, Exchange]:
        lab_x = call(lab, operation, fields("lab"))
        live_x = call(live, operation, fields("live"))
        comparison = compare_soap(operation, step, lab_x, live_x, equal=equal)
        comparison.differences = [redact(d, secrets + list(tokens.values()))
                                  for d in comparison.differences]
        results.append(comparison)
        return lab_x, live_x

    lab_x, live_x = both(
        "GenerateToken", "GenerateToken with the test account",
        lambda side: {"Utente": user, "Password": password, "WsKey": wskey},
        equal=("esito", "ErroreCod"),
    )
    tokens["lab"] = local_value(lab_x.text, "token") or ""
    tokens["live"] = local_value(live_x.text, "token") or ""
    if not tokens["live"]:
        results.append(Comparison("alloggiati", "GenerateToken", "token", "differs",
                                  differences=["no token from the live service: stopping"]))
        return results

    def auth(side: str) -> dict[str, str]:
        return {"Utente": user, "token": tokens[side]}

    both("Authentication_Test", "valid token", auth, equal=("esito", "ErroreCod"))
    both("Authentication_Test", "invalid token (error)",
         lambda side: {"Utente": user, "token": "PLABVERIFYINVALIDTOKEN"},
         equal=("esito", "ErroreCod", "ErroreDes"))

    today = datetime.now(UTC).date()
    both("Test", "one invented guest, valid record",
         lambda side: {**auth(side), "ElencoSchedine": [synthetic_record(today)]},
         equal=("esito", "ErroreCod", "SchedineValide"))
    both("Test", "record of 160 characters (format error)",
         lambda side: {**auth(side), "ElencoSchedine": [synthetic_record(today, length=160)]},
         equal=("esito", "ErroreCod", "SchedineValide"))
    both("Test", "arrival date in the future (field error)",
         lambda side: {**auth(side),
                       "ElencoSchedine": [synthetic_record(today + timedelta(days=30))]},
         equal=("esito", "ErroreCod", "SchedineValide"))
    both("Test", "invalid token (error)",
         lambda side: {"Utente": user, "token": "PLABVERIFYINVALIDTOKEN",
                       "ElencoSchedine": [synthetic_record(today)]},
         equal=("esito", "ErroreCod", "SchedineValide"))

    for table in ("Tipi_Documento", "Tipi_Alloggiato", "TipoErrore", "Luoghi"):
        lab_x, live_x = both("Tabella", f"Tabella {table} (structure)",
                             lambda side, t=table: {**auth(side), "tipo": t},
                             equal=("esito", "ErroreCod"))
        results.append(compare_table(table, lab_x, live_x))
    both("Tabella", "Tabella with invalid token (error)",
         lambda side: {"Utente": user, "token": "PLABVERIFYINVALIDTOKEN", "tipo": "Tipi_Documento"},
         equal=("esito", "ErroreCod"))
    results.append(Comparison(
        "alloggiati", "Tabella", "Tabella ListaAppartamenti", "not_verified",
        notes=["returns the real apartments of the account: not synthetic data"]))
    for operation, reason in (
        ("GestioneAppartamenti_Test", "outside the closed list of STA-51"),
        ("GestioneAppartamenti_FileUnico_Test", "outside the closed list of STA-51"),
        ("Send", "forbidden by STA-51: never called, not implemented in this client"),
        ("GestioneAppartamenti_Send", "forbidden (a Send variant)"),
        ("GestioneAppartamenti_FileUnico_Send", "forbidden (a Send variant)"),
        ("Ricevuta", "forbidden by STA-51: never called, not implemented in this client"),
        ("GestioneAppartamenti_AggiungiAppartamento", "writes on the real account"),
        ("GestioneAppartamenti_DisabilitaAppartamento", "writes on the real account"),
    ):
        results.append(Comparison("alloggiati", operation, "-", "not_verified", notes=[reason]))
    return results


def table_rows(text: str) -> list[list[str]]:
    csv_text = local_value(text, "CSV") or ""
    return [line.split(";") for line in csv_text.splitlines() if line.strip()]


def compare_table(table: str, lab: Exchange, live: Exchange) -> Comparison:
    """Header, row count and first-column codes of a Tabella CSV, Lab against live."""
    result = Comparison("alloggiati", "Tabella", f"Tabella {table} (content)", "match",
                        lab.status, live.status)
    lab_rows, live_rows = table_rows(lab.text), table_rows(live.text)
    if not live_rows:
        result.verdict = "differs"
        result.differences.append("live CSV empty")
        return result
    if lab_rows[:1] != live_rows[:1]:
        result.differences.append(f"header: Lab {lab_rows[:1]}, live {live_rows[:1]}")
    lab_codes = {row[0] for row in lab_rows[1:]}
    live_codes = {row[0] for row in live_rows[1:]}
    result.notes.append(f"rows: Lab {len(lab_rows) - 1}, live {len(live_rows) - 1}")
    missing, extra = sorted(live_codes - lab_codes), sorted(lab_codes - live_codes)
    if missing:
        result.differences.append(f"{len(missing)} codes only live, e.g. {missing[:8]}")
    if extra:
        result.differences.append(f"{len(extra)} codes only in the Lab, e.g. {extra[:8]}")
    lab_by_code = {row[0]: row for row in lab_rows[1:]}
    changed = [row[0] for row in live_rows[1:] if row[0] in lab_by_code
               and [c.strip() for c in lab_by_code[row[0]]] != [c.strip() for c in row]]
    if changed:
        result.differences.append(f"{len(changed)} rows differ, e.g. {changed[:8]}")
    if result.differences:
        result.verdict = "differs"
    return result


# -- Main -------------------------------------------------------------------------------------

RUNNERS = {"stripe": run_stripe, "channex": run_channex, "alloggiati": run_alloggiati}
LIVE_BASES: dict[str, Callable[[dict[str, str]], str]] = {
    "stripe": lambda env: STRIPE_BASE,
    "channex": lambda env: env["CHANNEX_BASE_URL"],
    "alloggiati": lambda env: ALLOGGIATI_URL,
}
LAB_BASES = {"stripe": "/stripe/v1", "channex": "/channex/api/v1",
             "alloggiati": "/alloggiati/service.asmx"}


def operation_verdicts(results: list[Comparison]) -> dict[tuple[str, str], str]:
    """Per operation: ``match`` when every compared step matches, ``differs`` when one does not,
    ``not_verified`` when no step was compared."""
    verdicts: dict[tuple[str, str], str] = {}
    for r in results:
        key = (r.provider, r.operation)
        current = verdicts.get(key)
        if r.verdict == "differs" or current == "differs":
            verdicts[key] = "differs"
        elif r.verdict == "match" or current == "match":
            verdicts[key] = "match"
        else:
            verdicts[key] = "not_verified"
    return verdicts


def markdown(results: list[Comparison], run_id: str, started: str) -> str:
    lines = [f"# Provider Lab ↔ test environments ({started}, run {run_id})", "",
             "## Summary per operation", "", "| Provider | Operation | Verdict |", "|---|---|---|"]
    lines += [f"| {provider} | {operation} | {verdict} |"
              for (provider, operation), verdict in operation_verdicts(results).items()]
    lines.append("")
    for provider in dict.fromkeys(r.provider for r in results):
        lines += [f"## {provider}", "",
                  "| Operation | Step | Verdict | Status Lab/live | Details |",
                  "|---|---|---|---|---|"]
        for r in (r for r in results if r.provider == provider):
            details = "; ".join(r.differences + r.notes).replace("|", "\\|") or "—"
            status = (f"{r.lab_status}/{r.live_status}" if r.lab_status is not None else "—")
            lines.append(f"| {r.operation} | {r.step} | {r.verdict} | {status} | "
                         f"{details[:600]} |")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--live", action="store_true",
                        help="actually call the test environments (otherwise: plan only)")
    parser.add_argument("--env-file", action="append", type=Path, default=[],
                        help="dotenv file(s) with the credentials; later files win")
    parser.add_argument("--providers", default="stripe,channex,alloggiati")
    parser.add_argument("--out", type=Path, help="directory for results.json and report.md")
    args = parser.parse_args(argv)
    providers = [p.strip() for p in args.providers.split(",") if p.strip()]
    unknown = [p for p in providers if p not in RUNNERS]
    if unknown:
        parser.error(f"unknown providers: {unknown}")

    if not args.live:
        print("Plan only (no network call). Pass --live to compare with the test environments.")
        for provider in providers:
            print(f"- {provider}: needs {', '.join(PROVIDER_VARIABLES[provider])}")
        return 0

    env = {**read_env_files(args.env_file), **{
        k: v for k, v in os.environ.items() if k in sum(PROVIDER_VARIABLES.values(), ())}}
    missing = {p: [v for v in PROVIDER_VARIABLES[p] if not env.get(v)] for p in providers}
    missing = {p: v for p, v in missing.items() if v}
    if missing:
        print(f"Missing variables, nothing called: {missing}", file=sys.stderr)
        return 2
    try:
        for provider in providers:
            GUARDS[provider](env)
    except GuardError as error:
        print(f"Guard: {error}", file=sys.stderr)
        return 2

    run_id = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    started = datetime.now(UTC).isoformat(timespec="seconds")
    results: list[Comparison] = []
    with lab_client() as lab_http, live_client() as live_http:
        for provider in providers:
            lab = Target("lab", lab_http, LAB_BASES[provider])
            live = Target("live", live_http, LIVE_BASES[provider](env))
            try:
                results.extend(RUNNERS[provider](env, run_id, lab, live))
            except GuardError as error:
                print(f"Guard: {error}", file=sys.stderr)
                return 2
            except Exception as error:  # report the failure, keep the other providers
                results.append(Comparison(provider, "run", "-", "differs",
                                          differences=[redact(f"{type(error).__name__}: "
                                                              f"{error}")[:400]]))

    secrets = [env.get(v, "") for vs in PROVIDER_VARIABLES.values() for v in vs]
    report = redact(markdown(results, run_id, started), secrets)
    payload = redact(json.dumps({"run": run_id, "started": started,
                                 "stripe_api_version": STRIPE_API_VERSION,
                                 "operations": {f"{p}.{o}": v for (p, o), v
                                                in operation_verdicts(results).items()},
                                 "results": [asdict(r) for r in results]}, indent=1), secrets)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "results.json").write_text(payload, encoding="utf-8")
        (args.out / "report.md").write_text(report, encoding="utf-8")
    print(report)
    compared = [r for r in results if r.verdict != "not_verified"]
    return 0 if all(r.verdict == "match" for r in compared) else 1


if __name__ == "__main__":
    sys.exit(main())
