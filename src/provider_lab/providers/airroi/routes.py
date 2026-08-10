from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

Action = Callable[[], Awaitable[tuple[Any, int, Any]]]


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/airroi/v1", tags=["AirROI"])

    async def execute(request: Request, operation: str, action: Action) -> Response:
        capture = TrafficCapture()
        if not request.headers.get("x-api-key"):
            return await auth_error(
                runtime,
                request,
                capture,
                provider="airroi",
                operation=operation,
                body={"error": "Unauthorized", "message": "X-API-KEY header required"},
            )
        early, rule_id, attempt = await apply_fault(
            runtime, request, capture, provider="airroi", operation=operation
        )
        if early is not None:
            return early
        body, status, request_body = await action()
        async with runtime.state.lock:
            runtime.state.resources["airroi"]["requests"].append(
                {
                    "id": runtime.state.next_id("airroi-request"),
                    "operation": operation,
                    "at": runtime.state.clock.now().isoformat(),
                }
            )
        return await record_json(
            runtime,
            request,
            capture,
            provider="airroi",
            operation=operation,
            body=body,
            status=status,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    async def json_body(request: Request) -> dict[str, Any]:
        try:
            value = await request.json()
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    def summary() -> dict[str, Any]:
        return {
            "occupancy": 0.72,
            "average_daily_rate": 178.0,
            "rev_par": 128.16,
            "revenue": 46785.6,
            "active_listings_count": 1248,
            "currency": "EUR",
        }

    def monthly(metric: str | None = None) -> list[dict[str, Any]]:
        rows = [
            {
                "date": "2026-06",
                "occupancy": 0.69,
                "average_daily_rate": 169.0,
                "rev_par": 116.61,
                "revenue": 3614.91,
                "booking_lead_time": 31.0,
                "length_of_stay": 3.2,
                "active_listings": 1210,
            },
            {
                "date": "2026-07",
                "occupancy": 0.75,
                "average_daily_rate": 187.0,
                "rev_par": 140.25,
                "revenue": 4347.75,
                "booking_lead_time": 36.0,
                "length_of_stay": 3.5,
                "active_listings": 1248,
            },
        ]
        if metric is None:
            return rows
        return [{"date": row["date"], metric: row[metric]} for row in rows]

    async def post_metrics(request: Request, operation: str, metric: str | None = None) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            return {"results": monthly(metric), "currency": "EUR"}, 200, payload

        return await execute(request, operation, action)

    @router.post("/calculator/estimate")
    async def estimate_revenue(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            bedrooms = int(payload.get("bedrooms", 1) or 1)
            guests = int(payload.get("guests", 2) or 2)
            revenue = round(28500 + bedrooms * 7200 + guests * 940, 2)
            return (
                {
                    "revenue": revenue,
                    "average_daily_rate": round(revenue / 262.8, 2),
                    "occupancy": 0.72,
                    "currency": "EUR",
                    "monthly": round(revenue / 12, 2),
                },
                200,
                payload,
            )

        return await execute(request, "estimate_revenue", action)

    @router.get("/markets/lookup")
    async def lookup_market(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return {"market": runtime.state.resources["airroi"]["markets"]["rome"]}, 200, None

        return await execute(request, "lookup_market", action)

    @router.get("/markets/search")
    async def search_markets(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            query = request.query_params.get("query", "").casefold()
            markets = list(runtime.state.resources["airroi"]["markets"].values())
            matches = [
                {
                    **market,
                    "full_name": ", ".join(
                        filter(None, [market["locality"], market["region"], market["country"]])
                    ),
                }
                for market in markets
                if not query or query in str(market).casefold()
            ]
            return {"entries": matches}, 200, None

        return await execute(request, "search_markets", action)

    @router.post("/markets/summary")
    async def market_summary(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            return {"summary": summary()}, 200, payload

        return await execute(request, "market_summary", action)

    @router.post("/markets/metrics/all")
    async def market_metrics_all(request: Request) -> Response:
        return await post_metrics(request, "market_metrics_all")

    @router.post("/markets/metrics/occupancy")
    async def market_occupancy(request: Request) -> Response:
        return await post_metrics(request, "market_occupancy", "occupancy")

    @router.post("/markets/metrics/average-daily-rate")
    async def market_adr(request: Request) -> Response:
        return await post_metrics(request, "market_adr", "average_daily_rate")

    @router.post("/markets/metrics/revpar")
    async def market_revpar(request: Request) -> Response:
        return await post_metrics(request, "market_revpar", "rev_par")

    @router.post("/markets/metrics/revenue")
    async def market_revenue(request: Request) -> Response:
        return await post_metrics(request, "market_revenue", "revenue")

    @router.post("/markets/metrics/booking-lead-time")
    async def market_lead_time(request: Request) -> Response:
        return await post_metrics(request, "market_lead_time", "booking_lead_time")

    @router.post("/markets/metrics/length-of-stay")
    async def market_length_of_stay(request: Request) -> Response:
        return await post_metrics(request, "market_length_of_stay", "length_of_stay")

    @router.post("/markets/metrics/active-listings")
    async def market_active_listings(request: Request) -> Response:
        return await post_metrics(request, "market_active_listings", "active_listings")

    @router.post("/markets/metrics/future/pacing")
    async def market_future_pacing(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            return (
                {
                    "results": [
                        {"date": "2026-09-01", "fill_rate": 0.48, "on_books_occupancy": 0.44},
                        {"date": "2026-10-01", "fill_rate": 0.33, "on_books_occupancy": 0.29},
                    ]
                },
                200,
                payload,
            )

        return await execute(request, "market_future_pacing", action)

    def listings() -> list[dict[str, Any]]:
        return list(runtime.state.resources["airroi"]["listings"].values())

    @router.get("/listings")
    async def get_listing(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            listing_id = request.query_params.get("id", "")
            listing = runtime.state.resources["airroi"]["listings"].get(listing_id)
            if listing is None:
                return {"error": "Listing not found"}, 404, None
            return listing, 200, None

        return await execute(request, "get_listing", action)

    @router.get("/listings/comparables")
    async def find_comparables(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return {"comparable_listings": listings()}, 200, None

        return await execute(request, "find_comparables", action)

    @router.post("/listings/batch")
    async def batch_listings(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            wanted = set(payload.get("listing_ids", []))
            return {"results": [item for item in listings() if item["id"] in wanted]}, 200, payload

        return await execute(request, "batch_listings", action)

    @router.post("/listings/search/market")
    async def search_listings_by_market(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            return {"results": listings(), "total": len(listings())}, 200, payload

        return await execute(request, "search_listings_by_market", action)

    @router.post("/listings/search/radius")
    async def search_listings_by_radius(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            payload = await json_body(request)
            return {"results": listings(), "total": len(listings())}, 200, payload

        return await execute(request, "search_listings_by_radius", action)

    @router.get("/listings/metrics/all")
    async def listing_metrics(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return {"results": monthly()}, 200, None

        return await execute(request, "listing_metrics", action)

    @router.get("/listings/future/rates")
    async def listing_future_rates(request: Request) -> Response:
        async def action() -> tuple[Any, int, Any]:
            return (
                {
                    "results": [
                        {"date": "2026-09-01", "rate": 184.0, "available": True},
                        {"date": "2026-09-02", "rate": 189.0, "available": True},
                    ],
                    "currency": "EUR",
                },
                200,
                None,
            )

        return await execute(request, "listing_future_rates", action)

    return router
