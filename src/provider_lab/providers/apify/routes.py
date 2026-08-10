import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from provider_lab.core.faults import consume_fault
from provider_lab.models import ApifyRun, RunStatus
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/apify/v2", tags=["Apify"])

    def dataset_for(actor_id: str, payload: Any) -> str:
        if not isinstance(payload, dict):
            return "google_places"
        if "searchStringsArray" in payload:
            return "google_places"
        if payload.get("sortBy") == "distance_from_search":
            return "booking_search"
        start_urls = payload.get("startUrls") or []
        first_url = start_urls[0].get("url", "") if start_urls else ""
        if "airbnb." in first_url or actor_id == "GsNzxEqZD57zampPY":
            return "airbnb_listing"
        if "booking." in first_url or actor_id == "yjWM4LlH3k8s5mjlN":
            return "booking_listing"
        return "google_places"

    async def authorized(request: Request, capture: TrafficCapture, operation: str) -> bool:
        if request.query_params.get("token") or request.headers.get("authorization"):
            return True
        body = {"error": {"type": "authentication-error", "message": "Token required"}}
        await capture.record(
            runtime,
            request,
            provider="apify",
            operation=operation,
            response_status=401,
            response_body=body,
        )
        return False

    async def apply_fault(
        request: Request, capture: TrafficCapture, operation: str
    ) -> tuple[Response | None, str | None, int]:
        effect, rule_id, attempt = await consume_fault(runtime, "apify", operation)
        if effect is None or effect.type == "normal":
            return None, rule_id, attempt
        if effect.type == "latency":
            await asyncio.sleep((effect.delay_ms or 0) / 1000)
            return None, rule_id, attempt
        if effect.type == "malformed_body":
            await capture.record(
                runtime,
                request,
                provider="apify",
                operation=operation,
                response_status=200,
                response_body="{malformed",
                response_headers={"content-type": "application/json"},
                fault_rule_id=rule_id,
                attempt_number=attempt,
            )
            return Response("{malformed", media_type="application/json"), rule_id, attempt
        status = effect.status or 500
        body = {"error": {"type": "provider-lab-fault", "message": f"Injected HTTP {status}"}}
        await capture.record(
            runtime,
            request,
            provider="apify",
            operation=operation,
            response_status=status,
            response_body=body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return JSONResponse(body, status_code=status), rule_id, attempt

    @router.post("/acts/{actor_id}/runs", status_code=201)
    async def start_actor(actor_id: str, request: Request) -> Response:
        capture = TrafficCapture()
        if not await authorized(request, capture, "start_actor"):
            return JSONResponse(
                {"error": {"type": "authentication-error", "message": "Token required"}},
                status_code=401,
            )
        fault_response, rule_id, attempt = await apply_fault(request, capture, "start_actor")
        if fault_response is not None:
            return fault_response
        request_body: Any = await request.json() if await request.body() else None
        async with runtime.state.lock:
            run_id = runtime.state.next_id("run")
            dataset_id = runtime.state.next_id("dataset")
            resource = dataset_for(actor_id, request_body)
            runtime.state.datasets["apify"][dataset_id] = list(
                runtime.state.datasets["apify"][resource]
            )
            run = ApifyRun(
                id=run_id,
                actId=actor_id,
                defaultDatasetId=dataset_id,
                startedAt=runtime.state.clock.now(),
            )
            runtime.state.apify_runs[run_id] = run
            body = {"data": run.model_dump(mode="json")}
        await capture.record(
            runtime,
            request,
            provider="apify",
            operation="start_actor",
            response_status=201,
            response_body=body,
            request_body=request_body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return JSONResponse(body, status_code=201)

    @router.get("/actor-runs/{run_id}")
    async def get_run(run_id: str, request: Request) -> Response:
        capture = TrafficCapture()
        if not await authorized(request, capture, "get_run"):
            return JSONResponse(
                {"error": {"type": "authentication-error", "message": "Token required"}},
                status_code=401,
            )
        fault_response, rule_id, attempt = await apply_fault(request, capture, "get_run")
        if fault_response is not None:
            return fault_response
        async with runtime.state.lock:
            run = runtime.state.apify_runs.get(run_id)
            if run is None:
                body = {"error": {"type": "record-not-found", "message": "Run not found"}}
                status = 404
            else:
                run.poll_count += 1
                if run.poll_count == 1:
                    run.status = RunStatus.running
                else:
                    run.status = RunStatus.succeeded
                    run.finishedAt = runtime.state.clock.advance(milliseconds=1)
                body = {"data": run.model_dump(mode="json")}
                status = 200
        await capture.record(
            runtime,
            request,
            provider="apify",
            operation="get_run",
            response_status=status,
            response_body=body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return JSONResponse(body, status_code=status)

    @router.get("/datasets/{dataset_id}/items")
    async def get_dataset(dataset_id: str, request: Request) -> Response:
        capture = TrafficCapture()
        if not await authorized(request, capture, "get_dataset"):
            return JSONResponse(
                {"error": {"type": "authentication-error", "message": "Token required"}},
                status_code=401,
            )
        fault_response, rule_id, attempt = await apply_fault(request, capture, "get_dataset")
        if fault_response is not None:
            return fault_response
        async with runtime.state.lock:
            records = runtime.state.datasets["apify"].get(dataset_id)
            body: Any = (
                records
                if records is not None
                else {"error": {"type": "record-not-found", "message": "Dataset not found"}}
            )
            status = 200 if records is not None else 404
        await capture.record(
            runtime,
            request,
            provider="apify",
            operation="get_dataset",
            response_status=status,
            response_body=body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return JSONResponse(body, status_code=status)

    return router
