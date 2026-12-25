"""Stripe webhook events and their signed delivery to the API (STA-70).

The Lab records an event wherever Stripe test mode emits one for the operations it simulates
(the sequences were read from ``GET /v1/events`` on test mode, see
``contracts/reference/stripe/consumed-surface.yaml``) and posts it to one configured endpoint,
as Stripe does:

* body: the event as JSON (``id``, ``object``, ``api_version``, ``created``, ``data.object``
  whole, ``data.previous_attributes`` on updates, ``livemode: false``, ``pending_webhooks``,
  ``request``, ``type``);
* header ``Stripe-Signature: t=<unix time>,v1=<hex HMAC-SHA256 of "<t>.<body>">`` with the
  endpoint's signing secret, so ``stripe.Webhook.construct_event`` accepts it. ``t`` is wall
  time at each attempt (the SDK refuses signatures older than five minutes), not the Lab clock;
* retries when the endpoint does not answer 2xx (or does not answer), on a configurable
  schedule; a manual resend is always possible.

Delivery runs on one background thread with its own HTTP client, so it does not depend on the
event loop of the request that produced the event. Events are delivered one at a time, in the
order they were produced. The URL and the secret come from the settings
(``PROVIDER_LAB_STRIPE_WEBHOOK_URL``, ``PROVIDER_LAB_STRIPE_WEBHOOK_SECRET``) or from the Control
API; the secret is never returned.
"""

from __future__ import annotations

import copy
import hashlib
import heapq
import hmac
import itertools
import json
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

USER_AGENT = "Stripe/1.0 (+https://stripe.com/docs/webhooks)"
RESPONSE_EXCERPT = 500


def new_event_id() -> str:
    """``evt_`` + 24 characters, unique across Lab restarts.

    The API deduplicates on the event id: a counter restarting at every Lab reset would make it
    drop the events of the next run as replays.
    """
    return "evt_" + uuid.uuid4().hex[:24]


def event(
    event_type: str,
    data_object: dict[str, Any],
    *,
    created: int,
    api_version: str,
    request_id: str | None,
    idempotency_key: str | None,
    previous_attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {"object": copy.deepcopy(data_object)}
    if previous_attributes is not None:
        data["previous_attributes"] = copy.deepcopy(previous_attributes)
    return {
        "id": new_event_id(),
        "object": "event",
        "api_version": api_version,
        "created": created,
        "data": data,
        "livemode": False,
        "pending_webhooks": 0,
        "request": {"id": request_id, "idempotency_key": idempotency_key},
        "type": event_type,
    }


def sign(payload: bytes, secret: str, timestamp: int) -> str:
    """The ``Stripe-Signature`` value Stripe sends (scheme ``v1``)."""
    signed = f"{timestamp}.".encode() + payload
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def encode(event_body: dict[str, Any]) -> bytes:
    """Stripe posts pretty-printed JSON (two-space indent)."""
    return json.dumps(event_body, indent=2).encode("utf-8")


def parse_schedule(raw: str | list[float] | tuple[float, ...]) -> tuple[float, ...]:
    """``"10,60,300"`` -> seconds to wait before each retry; empty means no retry."""
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",") if part.strip()]
        return tuple(float(part) for part in parts)
    return tuple(float(part) for part in raw)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class StripeWebhookDispatcher:
    """Event log, endpoint configuration and the delivery queue (thread-safe)."""

    def __init__(
        self,
        *,
        url: str | None = None,
        secret: str | None = None,
        retry_schedule: str | tuple[float, ...] = "10,60,300",
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._lock = threading.Condition()
        self._url = url or None
        self._secret = secret or None
        self._enabled_events: list[str] = ["*"]
        self._schedule = parse_schedule(retry_schedule)
        self._timeout = timeout
        self._transport = transport
        self._records: dict[str, dict[str, Any]] = {}
        self._queue: list[tuple[float, int, str]] = []
        self._sequence = itertools.count()
        self._generation = 0
        self._busy = False
        self._thread: threading.Thread | None = None

    # -- Configuration ----------------------------------------------------------------------

    def configure(
        self,
        *,
        url: str | None,
        secret: str | None,
        enabled_events: list[str] | None = None,
        retry_schedule: list[float] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._url = url or None
            if secret is not None:
                self._secret = secret or None
            if enabled_events is not None:
                self._enabled_events = list(enabled_events) or ["*"]
            if retry_schedule is not None:
                self._schedule = parse_schedule(retry_schedule)
            return self._endpoint_unlocked()

    def endpoint(self) -> dict[str, Any]:
        with self._lock:
            return self._endpoint_unlocked()

    def _endpoint_unlocked(self) -> dict[str, Any]:
        return {
            "url": self._url,
            "secret_configured": bool(self._secret),
            "enabled_events": list(self._enabled_events),
            "retry_schedule_seconds": list(self._schedule),
            "max_attempts": len(self._schedule) + 1,
        }

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._url and self._secret)

    def _enabled(self, event_type: str) -> bool:
        for pattern in self._enabled_events:
            if pattern == "*" or pattern == event_type:
                return True
            if pattern.endswith(".*") and event_type.startswith(pattern[:-1]):
                return True
        return False

    # -- Events -----------------------------------------------------------------------------

    def publish(self, event_body: dict[str, Any]) -> dict[str, Any]:
        """Record an event and queue its delivery (``skipped`` without an enabled endpoint)."""
        with self._lock:
            deliverable = bool(self._url and self._secret) and self._enabled(event_body["type"])
            event_body = copy.deepcopy(event_body)
            event_body["pending_webhooks"] = 1 if deliverable else 0
            record = {
                "event_id": event_body["id"],
                "type": event_body["type"],
                "created": event_body["created"],
                "recorded_at": _now_iso(),
                "status": "pending" if deliverable else "skipped",
                "skipped_reason": None if deliverable else self._skip_reason(event_body["type"]),
                "attempts": [],
                "next_attempt_at": _now_iso() if deliverable else None,
                "event": event_body,
            }
            self._records[event_body["id"]] = record
            if deliverable:
                self._schedule_unlocked(event_body["id"], 0.0)
            return copy.deepcopy(record)

    def _skip_reason(self, event_type: str) -> str:
        if not self._url:
            return "no webhook endpoint configured"
        if not self._secret:
            return "no signing secret configured"
        return f"{event_type} is not in the endpoint's enabled_events"

    def events(self) -> list[dict[str, Any]]:
        """Every event, oldest first (the payload included)."""
        with self._lock:
            return [copy.deepcopy(record["event"]) for record in self._records.values()]

    def deliveries(
        self, *, event_type: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        """Delivery summaries, oldest first."""
        with self._lock:
            return [
                self._summary(record)
                for record in self._records.values()
                if (event_type is None or record["type"] == event_type)
                and (status is None or record["status"] == status)
            ]

    def delivery(self, event_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._records.get(event_id)
            return copy.deepcopy(record) if record else None

    @staticmethod
    def _summary(record: dict[str, Any]) -> dict[str, Any]:
        last = record["attempts"][-1] if record["attempts"] else None
        data_object = record["event"]["data"]["object"]
        return {
            "event_id": record["event_id"],
            "type": record["type"],
            "object_id": data_object.get("id"),
            "created": record["created"],
            "status": record["status"],
            "skipped_reason": record["skipped_reason"],
            "attempt_count": len(record["attempts"]),
            "last_status_code": last["status_code"] if last else None,
            "last_error": last["error"] if last else None,
            "next_attempt_at": record["next_attempt_at"],
        }

    def reset(self) -> None:
        """Forget every event and pending retry (Lab reset); the endpoint stays configured."""
        with self._lock:
            self._records.clear()
            self._queue.clear()
            self._generation += 1
            self._lock.notify_all()

    # -- Delivery ---------------------------------------------------------------------------

    def resend(self, event_id: str) -> dict[str, Any] | None:
        """One manual attempt now, whatever the status; answers the updated record.

        A success ends the automatic retries; a failure leaves the retry plan as it was.
        """
        with self._lock:
            record = self._records.get(event_id)
            if record is None:
                return None
            if not (self._url and self._secret):
                raise RuntimeError("configure the webhook endpoint URL and secret first")
            body = record["event"]
        self._attempt(event_id, body, manual=True)
        return self.delivery(event_id)

    def drain(self, timeout: float = 10.0) -> bool:
        """Wait until no attempt is running and none is due now (tests and scripts)."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while True:
                due = self._queue and self._queue[0][0] <= time.monotonic()
                if not self._busy and not due:
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._lock.wait(min(remaining, 0.05))

    def _schedule_unlocked(self, event_id: str, delay: float) -> None:
        heapq.heappush(self._queue, (time.monotonic() + delay, next(self._sequence), event_id))
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run, name="stripe-webhooks", daemon=True
            )
            self._thread.start()
        self._lock.notify_all()

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._queue or self._queue[0][0] > time.monotonic():
                    wait = self._queue[0][0] - time.monotonic() if self._queue else None
                    self._lock.wait(wait)
                _, _, event_id = heapq.heappop(self._queue)
                record = self._records.get(event_id)
                if record is None or record["status"] in {"delivered", "failed"}:
                    continue
                body = record["event"]
                self._busy = True
            try:
                self._attempt(event_id, body, manual=False)
            finally:
                with self._lock:
                    self._busy = False
                    self._lock.notify_all()

    def _attempt(self, event_id: str, body: dict[str, Any], *, manual: bool) -> None:
        with self._lock:
            url, secret, generation = self._url, self._secret, self._generation
        payload = encode(body)
        started = time.monotonic()
        attempt: dict[str, Any] = {
            "at": _now_iso(),
            "manual": manual,
            "url": url,
            "status_code": None,
            "error": None,
            "response_excerpt": None,
            "duration_ms": None,
        }
        if not url or not secret:
            attempt["error"] = "no webhook endpoint configured"
        else:
            headers = {
                "content-type": "application/json; charset=utf-8",
                "user-agent": USER_AGENT,
                "stripe-signature": sign(payload, secret, int(time.time())),
            }
            try:
                with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                    response = client.post(url, content=payload, headers=headers)
                attempt["status_code"] = response.status_code
                attempt["response_excerpt"] = response.text[:RESPONSE_EXCERPT]
            except httpx.HTTPError as error:
                attempt["error"] = f"{type(error).__name__}: {error}"[:RESPONSE_EXCERPT]
        attempt["duration_ms"] = round((time.monotonic() - started) * 1000)
        succeeded = attempt["status_code"] is not None and 200 <= attempt["status_code"] < 300
        with self._lock:
            record = self._records.get(event_id)
            if record is None or generation != self._generation:
                return  # the Lab was reset meanwhile
            record["attempts"].append(attempt)
            attempt["number"] = len(record["attempts"])
            if succeeded:
                record["status"] = "delivered"
                record["next_attempt_at"] = None
                self._queue = [item for item in self._queue if item[2] != event_id]
                heapq.heapify(self._queue)
            elif not manual:
                automatic = sum(1 for item in record["attempts"] if not item["manual"])
                if automatic <= len(self._schedule):
                    delay = self._schedule[automatic - 1]
                    record["status"] = "retrying"
                    record["next_attempt_at"] = datetime.fromtimestamp(
                        time.time() + delay, UTC
                    ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                    self._schedule_unlocked(event_id, delay)
                else:
                    record["status"] = "failed"
                    record["next_attempt_at"] = None
            elif record["status"] == "skipped":
                record["status"] = "failed"  # a failed manual send of a never-sent event
            self._lock.notify_all()
