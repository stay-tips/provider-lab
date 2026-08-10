import csv
import io
import json
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from provider_lab.catalog import PROVIDERS
from provider_lab.models import ClockUpdate, ClockView, FaultRule, FaultRuleCreate
from provider_lab.runtime import Runtime


def _provider_summary(runtime: Runtime, provider: str) -> dict[str, Any]:
    definition = PROVIDERS.get(provider)
    if definition is None:
        raise HTTPException(status_code=404, detail="Provider not installed")
    resources = {
        name: value
        for name, value in runtime.state.resources.get(provider, {}).items()
        if name != "idempotency"
    }
    counts = {
        name: len(value) if hasattr(value, "__len__") else 0 for name, value in resources.items()
    }
    if provider == "apify":
        counts = {
            "runs": len(runtime.state.apify_runs),
            "datasets": len(runtime.state.datasets.get("apify", {})),
        }
    counts["faults"] = sum(rule.provider == provider for rule in runtime.state.faults.values())
    counts["traffic"] = sum(entry.provider == provider for entry in runtime.state.traffic)
    return {
        "id": provider,
        "name": definition["name"],
        "protocol": definition["protocol"],
        "readiness": "ready",
        "operations": definition["operations"],
        "resource_types": list(runtime.state.datasets.get(provider, {})) + list(resources),
        "counts": counts,
    }


def _parse_csv(raw: str) -> list[dict[str, Any]]:
    try:
        reader = csv.DictReader(io.StringIO(raw))
        if not reader.fieldnames or "id" not in reader.fieldnames:
            raise HTTPException(status_code=422, detail="CSV requires a header containing 'id'")
        records: list[dict[str, Any]] = []
        for row_number, row in enumerate(reader, start=2):
            if not row.get("id"):
                raise HTTPException(status_code=422, detail=f"Row {row_number}: id is required")
            parsed: dict[str, Any] = {}
            for key, value in row.items():
                if key is None:
                    raise HTTPException(status_code=422, detail=f"Row {row_number}: extra columns")
                value = value or ""
                if value.startswith(("{", "[")):
                    try:
                        parsed[key] = json.loads(value)
                    except json.JSONDecodeError as error:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Row {row_number}, column {key}: invalid JSON",
                        ) from error
                else:
                    parsed[key] = value
            records.append(parsed)
        return records
    except csv.Error as error:
        raise HTTPException(status_code=422, detail=f"Invalid CSV: {error}") from error


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/health", tags=["System"])
    async def health() -> dict[str, Any]:
        return {
            "status": "ready",
            "surface": "management",
            "providers": list(PROVIDERS),
            "clock": runtime.state.clock.now(),
        }

    @router.get("/providers", tags=["Providers"])
    async def providers() -> list[dict[str, Any]]:
        return [_provider_summary(runtime, provider) for provider in PROVIDERS]

    @router.get("/providers/{provider}", tags=["Providers"])
    async def provider_detail(provider: str) -> dict[str, Any]:
        return _provider_summary(runtime, provider)

    @router.get("/providers/{provider}/state", tags=["Providers"])
    async def provider_state(provider: str) -> dict[str, Any]:
        _provider_summary(runtime, provider)
        async with runtime.state.lock:
            if provider == "apify":
                return {
                    "runs": {
                        key: value.model_dump(mode="json")
                        for key, value in runtime.state.apify_runs.items()
                    },
                    "datasets": runtime.state.datasets[provider],
                }
            return runtime.state.resources[provider]

    @router.post("/providers/{provider}/reset", tags=["Providers"])
    async def reset_provider(provider: str) -> dict[str, str]:
        _provider_summary(runtime, provider)
        await runtime.state.reset_provider(provider)
        return {"status": "reset", "provider": provider}

    @router.post("/reset", tags=["System"])
    async def reset() -> dict[str, str]:
        await runtime.state.reset()
        return {"status": "reset"}

    @router.get("/traffic", tags=["Traffic"])
    async def traffic(provider: str | None = None) -> list[dict[str, Any]]:
        async with runtime.state.lock:
            entries = runtime.state.traffic
            if provider:
                entries = [entry for entry in entries if entry.provider == provider]
            return [entry.model_dump(mode="json") for entry in reversed(entries)]

    @router.get("/traffic/{request_id}", tags=["Traffic"])
    async def traffic_detail(request_id: str) -> dict[str, Any]:
        async with runtime.state.lock:
            entry = next((item for item in runtime.state.traffic if item.id == request_id), None)
            if entry is None:
                raise HTTPException(status_code=404, detail="Traffic entry not found")
            return entry.model_dump(mode="json")

    @router.delete("/traffic", status_code=204, tags=["Traffic"])
    async def clear_traffic(provider: str | None = None) -> Response:
        async with runtime.state.lock:
            if provider is None:
                runtime.state.traffic.clear()
            else:
                runtime.state.traffic = [
                    entry for entry in runtime.state.traffic if entry.provider != provider
                ]
        return Response(status_code=204)

    @router.get("/faults", tags=["Faults"])
    async def faults(provider: str | None = None) -> list[dict[str, Any]]:
        async with runtime.state.lock:
            rules = runtime.state.faults.values()
            if provider:
                rules = [rule for rule in rules if rule.provider == provider]
            return [rule.model_dump(mode="json") for rule in rules]

    @router.post("/faults", status_code=201, tags=["Faults"])
    async def create_fault(payload: FaultRuleCreate) -> dict[str, Any]:
        _provider_summary(runtime, payload.provider)
        rule = FaultRule(**payload.model_dump())
        async with runtime.state.lock:
            runtime.state.faults[rule.id] = rule
        return rule.model_dump(mode="json")

    @router.delete("/faults/{fault_id}", status_code=204, tags=["Faults"])
    async def delete_fault(fault_id: str) -> Response:
        async with runtime.state.lock:
            if runtime.state.faults.pop(fault_id, None) is None:
                raise HTTPException(status_code=404, detail="Fault rule not found")
        return Response(status_code=204)

    @router.get("/datasets/{provider}/{resource}", tags=["Datasets"])
    async def get_dataset(provider: str, resource: str) -> list[dict[str, Any]]:
        _provider_summary(runtime, provider)
        async with runtime.state.lock:
            dataset = runtime.state.datasets.get(provider, {}).get(resource)
            if dataset is None:
                provider_resource = runtime.state.resources.get(provider, {}).get(resource)
                if isinstance(provider_resource, dict):
                    dataset = list(provider_resource.values())
                elif isinstance(provider_resource, list):
                    dataset = provider_resource
            if dataset is None:
                raise HTTPException(status_code=404, detail="Dataset not found")
            return dataset

    @router.post("/datasets/{provider}/{resource}/import", tags=["Datasets"])
    async def import_dataset(
        provider: str,
        resource: str,
        request: Request,
        mode: Annotated[Literal["validate_only", "replace", "upsert"], Query()] = "validate_only",
    ) -> dict[str, Any]:
        _provider_summary(runtime, provider)
        records = _parse_csv((await request.body()).decode("utf-8-sig"))
        if mode == "validate_only":
            return {"valid": True, "mode": mode, "count": len(records), "records": records}
        async with runtime.state.lock:
            if provider == "apify":
                target = runtime.state.datasets.setdefault(provider, {}).setdefault(resource, [])
                if mode == "replace":
                    runtime.state.datasets[provider][resource] = records
                else:
                    by_id = {record["id"]: record for record in target}
                    for record in records:
                        by_id[record["id"]] = record
                    runtime.state.datasets[provider][resource] = list(by_id.values())
            else:
                resources = runtime.state.resources.setdefault(provider, {})
                existing = resources.get(resource)
                if existing is None:
                    raise HTTPException(status_code=404, detail="Resource type not found")
                if isinstance(existing, dict):
                    if mode == "replace":
                        resources[resource] = {record["id"]: record for record in records}
                    else:
                        existing.update({record["id"]: record for record in records})
                elif mode == "replace":
                    resources[resource] = records
                else:
                    by_id = {record["id"]: record for record in existing}
                    by_id.update({record["id"]: record for record in records})
                    resources[resource] = list(by_id.values())
        return {"valid": True, "mode": mode, "count": len(records)}

    @router.get("/datasets/{provider}/{resource}/export", tags=["Datasets"])
    async def export_dataset(provider: str, resource: str) -> StreamingResponse:
        records = await get_dataset(provider, resource)
        fieldnames = list(dict.fromkeys(key for record in records for key in record)) or ["id"]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow(
                {
                    key: json.dumps(value) if isinstance(value, (dict, list)) else value
                    for key, value in record.items()
                }
            )
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"content-disposition": f'attachment; filename="{provider}-{resource}.csv"'},
        )

    @router.get("/callbacks", tags=["Callbacks"])
    async def callbacks(provider: str | None = None) -> list[dict[str, Any]]:
        async with runtime.state.lock:
            values = runtime.state.callbacks.values()
            if provider:
                values = [item for item in values if item.provider == provider]
            return [item.model_dump(mode="json") for item in values]

    @router.post("/callbacks/{callback_id}/deliver", tags=["Callbacks"])
    async def deliver_callback(callback_id: str) -> dict[str, Any]:
        async with runtime.state.lock:
            callback = runtime.state.callbacks.get(callback_id)
            if callback is None:
                raise HTTPException(status_code=404, detail="Callback not found")
            callback.attempts += 1
            target_url, payload = callback.target_url, callback.payload
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(target_url, json=payload)
            status = "delivered" if response.is_success else "failed"
        except httpx.HTTPError:
            status = "failed"
        async with runtime.state.lock:
            callback.status = status
            return callback.model_dump(mode="json")

    @router.post("/callbacks/{callback_id}/replay", tags=["Callbacks"])
    async def replay_callback(callback_id: str) -> dict[str, Any]:
        return await deliver_callback(callback_id)

    @router.delete("/callbacks/{callback_id}", status_code=204, tags=["Callbacks"])
    async def delete_callback(callback_id: str) -> Response:
        async with runtime.state.lock:
            if runtime.state.callbacks.pop(callback_id, None) is None:
                raise HTTPException(status_code=404, detail="Callback not found")
        return Response(status_code=204)

    @router.get("/clock", response_model=ClockView, tags=["Determinism"])
    async def get_clock() -> ClockView:
        return ClockView(now=runtime.state.clock.now(), seed=runtime.state.seed)

    @router.put("/clock", response_model=ClockView, tags=["Determinism"])
    async def put_clock(payload: ClockUpdate) -> ClockView:
        async with runtime.state.lock:
            runtime.state.clock.set(payload.now)
            return ClockView(now=runtime.state.clock.now(), seed=runtime.state.seed)

    return router
