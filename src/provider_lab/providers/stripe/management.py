"""Control API for the Stripe webhook events (STA-70), on the management port.

* ``GET  /api/providers/stripe/webhooks/endpoint``: URL, enabled events, retry plan (the
  secret is never returned, only whether it is set);
* ``PUT  /api/providers/stripe/webhooks/endpoint``: ``{"url", "secret"?, "enabled_events"?,
  "retry_schedule_seconds"?}``; ``url: null`` stops the deliveries;
* ``GET  /api/providers/stripe/webhooks/deliveries?type=&status=``: every event with the outcome
  of its delivery (``pending``, ``retrying``, ``delivered``, ``failed``, ``skipped``);
* ``GET  /api/providers/stripe/webhooks/deliveries/{event_id}``: the event as sent and every
  attempt (time, status code, excerpt of the answer, error);
* ``POST /api/providers/stripe/webhooks/deliveries/{event_id}/resend``: one attempt now.
"""

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from provider_lab.runtime import Runtime


class WebhookEndpointUpdate(BaseModel):
    url: str | None = Field(description="Where to post the events; null stops the deliveries")
    secret: str | None = Field(
        default=None,
        description="Signing secret shared with the API (synthetic locally); omitted: unchanged",
    )
    enabled_events: list[str] | None = Field(
        default=None, description='Event types, "*" or "charge.*"; omitted: unchanged'
    )
    retry_schedule_seconds: list[float] | None = Field(
        default=None, description="Seconds before each retry; omitted: unchanged"
    )


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/api/providers/stripe/webhooks", tags=["Stripe webhooks"])
    dispatcher = runtime.stripe_webhooks

    @router.get("/endpoint")
    async def get_endpoint() -> dict[str, Any]:
        return dispatcher.endpoint()

    @router.put("/endpoint")
    async def put_endpoint(payload: WebhookEndpointUpdate) -> dict[str, Any]:
        if payload.url is not None and not payload.url.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="url must be an http(s) URL")
        return dispatcher.configure(
            url=payload.url,
            secret=payload.secret,
            enabled_events=payload.enabled_events,
            retry_schedule=payload.retry_schedule_seconds,
        )

    @router.get("/deliveries")
    async def deliveries(
        type: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        return dispatcher.deliveries(event_type=type, status=status)

    @router.get("/deliveries/{event_id}")
    async def delivery(event_id: str) -> dict[str, Any]:
        found = dispatcher.delivery(event_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Event not found")
        return found

    @router.post("/deliveries/{event_id}/resend")
    async def resend(event_id: str) -> dict[str, Any]:
        try:
            found = await asyncio.to_thread(dispatcher.resend, event_id)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        if found is None:
            raise HTTPException(status_code=404, detail="Event not found")
        return found

    return router
