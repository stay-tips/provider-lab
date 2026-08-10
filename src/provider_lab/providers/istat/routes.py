import csv
import io

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

FIELDS = ["codice_istat", "denominazione", "provincia", "sigla_provincia", "regione"]


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/istat", tags=["ISTAT"])

    @router.get("/comuni.csv")
    async def download_comuni(request: Request) -> Response:
        capture = TrafficCapture()
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="istat",
            operation="download_comuni",
        )
        if early is not None:
            return early
        async with runtime.state.lock:
            records = list(runtime.state.resources["istat"]["comuni"].values())
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
        body = output.getvalue()
        await capture.record(
            runtime,
            request,
            provider="istat",
            operation="download_comuni",
            response_status=200,
            response_body=body,
            response_headers={"content-type": "text/csv; charset=utf-8"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(
            body,
            media_type="text/csv",
            headers={"content-disposition": 'attachment; filename="comuni.csv"'},
        )

    return router
