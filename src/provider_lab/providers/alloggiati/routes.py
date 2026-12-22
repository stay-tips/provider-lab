from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.providers.alloggiati.service import (
    AlloggiatiService,
    SoapRequestError,
    parse_soap_request,
    soap_fault,
)
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/alloggiati", tags=["AlloggiatiWeb"])
    service = AlloggiatiService(runtime)

    @router.get("/service.asmx")
    async def get_wsdl(request: Request) -> Response:
        capture = TrafficCapture()
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="alloggiatiweb",
            operation="get_wsdl",
        )
        if early is not None:
            return early

        address = f"{str(request.base_url).rstrip('/')}/alloggiati/service.asmx"
        body = (
            service.wsdl(address)
            if "wsdl" in request.query_params
            else "AlloggiatiWeb Provider Lab"
        )
        await capture.record(
            runtime,
            request,
            provider="alloggiatiweb",
            operation="get_wsdl",
            response_status=200,
            response_body=body,
            response_headers={"content-type": "text/xml; charset=utf-8"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, media_type="text/xml")

    @router.post("/service.asmx")
    async def soap_operation(request: Request) -> Response:
        capture = TrafficCapture()
        raw = await request.body()
        try:
            soap_request = parse_soap_request(raw)
        except (ET.ParseError, SoapRequestError) as error:
            body = soap_fault(str(error))
            return Response(body, status_code=500, media_type="text/xml")

        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="alloggiatiweb",
            operation=soap_request.operation_id,
        )
        if early is not None:
            return early

        body = await service.execute(soap_request)
        body_text = body.decode("utf-8")
        media_type = "application/soap+xml" if soap_request.is_soap12 else "text/xml"
        await capture.record(
            runtime,
            request,
            provider="alloggiatiweb",
            operation=soap_request.operation_id,
            response_status=200,
            response_body=body_text,
            request_body=raw.decode("utf-8", errors="replace"),
            response_headers={"content-type": f"{media_type}; charset=utf-8"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, media_type=media_type)

    return router
