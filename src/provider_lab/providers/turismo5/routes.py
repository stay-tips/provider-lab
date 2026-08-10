from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SERVICE_NS = "http://checkin.ws.service.turismo5.gies.it/"

WSDL = f"""<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="http://schemas.xmlsoap.org/wsdl/"
 xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/"
 xmlns:tns="{SERVICE_NS}" targetNamespace="{SERVICE_NS}">
  <message name="inviaMovimentazioneRequest"/>
  <message name="inviaMovimentazioneResponse"/>
  <portType name="CheckinPortType">
    <operation name="inviaMovimentazione">
      <input message="tns:inviaMovimentazioneRequest"/>
      <output message="tns:inviaMovimentazioneResponse"/>
    </operation>
  </portType>
  <binding name="CheckinBinding" type="tns:CheckinPortType">
    <soap:binding transport="http://schemas.xmlsoap.org/soap/http" style="document"/>
    <operation name="inviaMovimentazione"><soap:operation soapAction=""/></operation>
  </binding>
  <service name="CheckinService">
    <port name="CheckinPort" binding="tns:CheckinBinding">
      <soap:address location="http://127.0.0.1:9090/turismo5/service"/>
    </port>
  </service>
</definitions>
"""


def _soap_response(*, success: bool, message: str = "") -> bytes:
    envelope = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(envelope, f"{{{SOAP_NS}}}Body")
    response = ET.SubElement(body, f"{{{SERVICE_NS}}}inviaMovimentazioneResponse")
    results = ET.SubElement(response, "risultatiGiorno")
    ET.SubElement(results, "successo").text = "true" if success else "false"
    if message:
        ET.SubElement(results, "errore").text = message
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/turismo5", tags=["Turismo5 / ROSS1000"])

    @router.get("/service")
    async def get_wsdl(request: Request) -> Response:
        capture = TrafficCapture()
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="turismo5",
            operation="get_wsdl",
        )
        if early is not None:
            return early
        body = WSDL if "wsdl" in request.query_params else "Turismo5 Provider Lab SOAP service"
        await capture.record(
            runtime,
            request,
            provider="turismo5",
            operation="get_wsdl",
            response_status=200,
            response_body=body,
            response_headers={"content-type": "text/xml; charset=utf-8"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, media_type="text/xml")

    @router.post("/service")
    async def send_movement(request: Request) -> Response:
        capture = TrafficCapture()
        if not request.headers.get("authorization", "").startswith("Basic "):
            body = _soap_response(success=False, message="Credenziali mancanti")
            body_text = body.decode("utf-8")
            await capture.record(
                runtime,
                request,
                provider="turismo5",
                operation="inviaMovimentazione",
                response_status=401,
                response_body=body_text,
                response_headers={"content-type": "text/xml; charset=utf-8"},
            )
            return Response(body, status_code=401, media_type="text/xml")
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="turismo5",
            operation="inviaMovimentazione",
        )
        if early is not None:
            return early
        raw = await request.body()
        try:
            root = ET.fromstring(raw)
            local_names = {element.tag.rsplit("}", 1)[-1] for element in root.iter()}
            if "inviaMovimentazione" not in local_names:
                raise ValueError("Missing inviaMovimentazione")
            values = {
                element.tag.rsplit("}", 1)[-1]: (element.text or "") for element in root.iter()
            }
            facility_code = values.get("codice", "")
            movement_date = values.get("data", "")
            if not facility_code or not movement_date:
                raise ValueError("codice and data are required")
            async with runtime.state.lock:
                submission_id = runtime.state.next_id("turismo5-submission")
                runtime.state.resources["turismo5"]["submissions"][submission_id] = {
                    "id": submission_id,
                    "facility_code": facility_code,
                    "date": movement_date,
                    "status": "accepted",
                }
            body = _soap_response(success=True)
            status = 200
        except (ET.ParseError, ValueError) as error:
            body = _soap_response(success=False, message=str(error))
            status = 500
        body_text = body.decode("utf-8")
        await capture.record(
            runtime,
            request,
            provider="turismo5",
            operation="inviaMovimentazione",
            response_status=status,
            response_body=body_text,
            request_body=raw.decode("utf-8", errors="replace"),
            response_headers={"content-type": "text/xml; charset=utf-8"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, status_code=status, media_type="text/xml")

    return router
