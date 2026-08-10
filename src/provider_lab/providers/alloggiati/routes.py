import base64
from datetime import timedelta
from typing import Any
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

SOAP11_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SOAP12_NS = "http://www.w3.org/2003/05/soap-envelope"
SERVICE_NS = "AlloggiatiService"
OPERATIONS = [
    "GenerateToken",
    "Authentication_Test",
    "Test",
    "GestioneAppartamenti_Test",
    "GestioneAppartamenti_FileUnico_Test",
    "Send",
    "GestioneAppartamenti_Send",
    "GestioneAppartamenti_FileUnico_Send",
    "Tabella",
    "Ricevuta",
    "GestioneAppartamenti_AggiungiAppartamento",
    "GestioneAppartamenti_DisabilitaAppartamento",
]
OPERATION_IDS = {
    "GenerateToken": "generate_token",
    "Authentication_Test": "authentication_test",
    "Test": "test_records",
    "GestioneAppartamenti_Test": "test_apartment_records",
    "GestioneAppartamenti_FileUnico_Test": "test_apartment_file",
    "Send": "send_records",
    "GestioneAppartamenti_Send": "send_apartment_records",
    "GestioneAppartamenti_FileUnico_Send": "send_apartment_file",
    "Tabella": "download_table",
    "Ricevuta": "get_receipt",
    "GestioneAppartamenti_AggiungiAppartamento": "register_apartment",
    "GestioneAppartamenti_DisabilitaAppartamento": "disable_apartment",
}


def _q(name: str) -> str:
    return f"{{{SERVICE_NS}}}{name}"


def _local(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _first(root: ET.Element, name: str, default: str = "") -> str:
    for element in root.iter():
        if _local(element) == name:
            return element.text or default
    return default


def _values(root: ET.Element, name: str) -> list[str]:
    return [element.text or "" for element in root.iter() if _local(element) == name]


def _child(parent: ET.Element, name: str, text: Any | None = None) -> ET.Element:
    element = ET.SubElement(parent, _q(name))
    if text is not None:
        element.text = str(text)
    return element


def _outcome(parent: ET.Element, name: str, success: bool, detail: str = "") -> ET.Element:
    outcome = _child(parent, name)
    _child(outcome, "esito", str(success).lower())
    _child(outcome, "ErroreCod", "" if success else "1")
    _child(outcome, "ErroreDes", "" if success else detail or "Token non valido")
    if detail:
        _child(outcome, "ErroreDettaglio", detail)
    return outcome


def _envelope(operation: str, *, soap_ns: str = SOAP11_NS) -> tuple[ET.Element, ET.Element]:
    envelope = ET.Element(f"{{{soap_ns}}}Envelope")
    body = ET.SubElement(envelope, f"{{{soap_ns}}}Body")
    response = _child(body, f"{operation}Response")
    return envelope, response


def _xml(envelope: ET.Element) -> bytes:
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def _wsdl(address: str) -> str:
    request_fields = {
        "GenerateToken": [("Utente", "string"), ("Password", "string"), ("WsKey", "string")],
        "Authentication_Test": [("Utente", "string"), ("token", "string")],
        "Test": [
            ("Utente", "string"),
            ("token", "string"),
            ("ElencoSchedine", "tns:ArrayOfString"),
        ],
        "GestioneAppartamenti_Test": [
            ("Utente", "string"),
            ("token", "string"),
            ("ElencoSchedine", "tns:ArrayOfString"),
            ("IdAppartamento", "int"),
        ],
        "GestioneAppartamenti_FileUnico_Test": [
            ("Utente", "string"),
            ("token", "string"),
            ("ElencoSchedine", "tns:ArrayOfString"),
        ],
        "Send": [
            ("Utente", "string"),
            ("token", "string"),
            ("ElencoSchedine", "tns:ArrayOfString"),
        ],
        "GestioneAppartamenti_Send": [
            ("Utente", "string"),
            ("token", "string"),
            ("ElencoSchedine", "tns:ArrayOfString"),
            ("IdAppartamento", "int"),
        ],
        "GestioneAppartamenti_FileUnico_Send": [
            ("Utente", "string"),
            ("token", "string"),
            ("ElencoSchedine", "tns:ArrayOfString"),
        ],
        "Tabella": [("Utente", "string"), ("token", "string"), ("tipo", "string")],
        "Ricevuta": [("Utente", "string"), ("token", "string"), ("Data", "dateTime")],
        "GestioneAppartamenti_AggiungiAppartamento": [
            ("Utente", "string"),
            ("token", "string"),
            ("Descrizione", "string"),
            ("ComuneCodice", "string"),
            ("Indirizzo", "string"),
            ("Proprietario", "string"),
        ],
        "GestioneAppartamenti_DisabilitaAppartamento": [
            ("Utente", "string"),
            ("token", "string"),
            ("IdAppartamento", "int"),
        ],
    }
    record_operations = {
        "Test",
        "GestioneAppartamenti_Test",
        "GestioneAppartamenti_FileUnico_Test",
        "Send",
        "GestioneAppartamenti_Send",
        "GestioneAppartamenti_FileUnico_Send",
    }

    def element(name: str, fields: list[tuple[str, str]]) -> str:
        children = "".join(
            f'<xsd:element name="{field}" '
            f'type="{kind if kind.startswith("tns:") else f"xsd:{kind}"}" '
            'minOccurs="0" maxOccurs="1"/>'
            for field, kind in fields
        )
        return (
            f'<xsd:element name="{name}"><xsd:complexType><xsd:sequence>{children}'
            "</xsd:sequence></xsd:complexType></xsd:element>"
        )

    schema_elements = []
    for operation in OPERATIONS:
        schema_elements.append(element(operation, request_fields[operation]))
        if operation == "GenerateToken":
            response_fields = [
                ("GenerateTokenResult", "tns:TokenInfo"),
                ("result", "tns:Outcome"),
            ]
        elif operation in record_operations:
            response_fields = [
                (f"{operation}Result", "tns:Outcome"),
                ("result", "tns:RecordResult"),
            ]
        elif operation == "Tabella":
            response_fields = [("TabellaResult", "tns:Outcome"), ("CSV", "string")]
        elif operation == "Ricevuta":
            response_fields = [("RicevutaResult", "tns:Outcome"), ("PDF", "base64Binary")]
        else:
            response_fields = [(f"{operation}Result", "tns:Outcome")]
        schema_elements.append(element(f"{operation}Response", response_fields))

    types = (
        '<types><xsd:schema elementFormDefault="qualified" targetNamespace="AlloggiatiService">'
        '<xsd:complexType name="Outcome"><xsd:sequence>'
        '<xsd:element name="esito" type="xsd:boolean"/>'
        '<xsd:element name="ErroreCod" type="xsd:string" minOccurs="0"/>'
        '<xsd:element name="ErroreDes" type="xsd:string" minOccurs="0"/>'
        '<xsd:element name="ErroreDettaglio" type="xsd:string" minOccurs="0"/>'
        "</xsd:sequence></xsd:complexType>"
        '<xsd:complexType name="TokenInfo"><xsd:sequence>'
        '<xsd:element name="issued" type="xsd:dateTime"/>'
        '<xsd:element name="expires" type="xsd:dateTime"/>'
        '<xsd:element name="token" type="xsd:string"/>'
        "</xsd:sequence></xsd:complexType>"
        '<xsd:complexType name="ArrayOfString"><xsd:sequence>'
        '<xsd:element name="string" type="xsd:string" minOccurs="0" maxOccurs="unbounded"/>'
        "</xsd:sequence></xsd:complexType>"
        '<xsd:complexType name="ArrayOfOutcome"><xsd:sequence>'
        '<xsd:element name="EsitoOperazioneServizio" type="tns:Outcome" '
        'minOccurs="0" maxOccurs="unbounded"/>'
        "</xsd:sequence></xsd:complexType>"
        '<xsd:complexType name="RecordResult"><xsd:sequence>'
        '<xsd:element name="SchedineValide" type="xsd:int"/>'
        '<xsd:element name="Dettaglio" type="tns:ArrayOfOutcome" minOccurs="0"/>'
        "</xsd:sequence></xsd:complexType>"
        f"{''.join(schema_elements)}</xsd:schema></types>"
    )
    messages = "".join(
        f'<message name="{operation}SoapIn"><part name="parameters" '
        f'element="tns:{operation}"/></message><message name="{operation}SoapOut">'
        f'<part name="parameters" element="tns:{operation}Response"/></message>'
        for operation in OPERATIONS
    )
    port_operations = "".join(
        f'<operation name="{operation}"><input message="tns:{operation}SoapIn"/>'
        f'<output message="tns:{operation}SoapOut"/></operation>'
        for operation in OPERATIONS
    )
    binding_operations = "".join(
        f'<operation name="{operation}"><soap:operation '
        f'soapAction="AlloggiatiService/{operation}" style="document"/>'
        '<input><soap:body use="literal"/></input><output><soap:body use="literal"/></output>'
        "</operation>"
        for operation in OPERATIONS
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<definitions xmlns="http://schemas.xmlsoap.org/wsdl/" '
        'xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
        'xmlns:tns="AlloggiatiService" targetNamespace="AlloggiatiService">'
        f'{types}{messages}<portType name="ServiceSoap">{port_operations}</portType>'
        '<binding name="ServiceSoap" type="tns:ServiceSoap">'
        f'<soap:binding transport="http://schemas.xmlsoap.org/soap/http"/>{binding_operations}'
        '</binding><service name="Service"><port name="ServiceSoap" '
        'binding="tns:ServiceSoap">'
        f'<soap:address location="{address}"/></port></service></definitions>'
    )


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/alloggiati", tags=["AlloggiatiWeb"])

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
        body = _wsdl(address) if "wsdl" in request.query_params else "AlloggiatiWeb Provider Lab"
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
            root = ET.fromstring(raw)
            operation = next(
                (_local(item) for item in root.iter() if _local(item) in OPERATIONS), ""
            )
            if not operation:
                raise ValueError("Unknown SOAP operation")
        except (ET.ParseError, ValueError) as error:
            envelope, body = _envelope("Fault")
            _child(body, "faultcode", "Client")
            _child(body, "faultstring", str(error))
            return Response(_xml(envelope), status_code=500, media_type="text/xml")

        operation_id = OPERATION_IDS[operation]
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="alloggiatiweb",
            operation=operation_id,
        )
        if early is not None:
            return early
        soap_ns = SOAP12_NS if root.tag.startswith(f"{{{SOAP12_NS}}}") else SOAP11_NS
        envelope, response = _envelope(operation, soap_ns=soap_ns)
        async with runtime.state.lock:
            resources = runtime.state.resources["alloggiatiweb"]
            user = _first(root, "Utente")
            token = _first(root, "token")
            token_valid = bool(token and resources["tokens"].get(token, {}).get("utente") == user)

            if operation == "GenerateToken":
                credentials_valid = all(
                    [_first(root, "Utente"), _first(root, "Password"), _first(root, "WsKey")]
                )
                token_id = runtime.state.next_id("alloggiati-token") if credentials_valid else ""
                issued = runtime.state.clock.now()
                if credentials_valid:
                    resources["tokens"][token_id] = {
                        "id": token_id,
                        "utente": user,
                        "expires": (issued + timedelta(minutes=60)).isoformat(),
                    }
                token_info = _child(response, "GenerateTokenResult")
                _child(token_info, "issued", issued.isoformat())
                _child(token_info, "expires", (issued + timedelta(minutes=60)).isoformat())
                _child(token_info, "token", token_id)
                _outcome(response, "result", credentials_valid, "Credenziali mancanti")
            elif operation == "Authentication_Test":
                _outcome(response, "Authentication_TestResult", token_valid)
            elif operation in {
                "Test",
                "GestioneAppartamenti_Test",
                "GestioneAppartamenti_FileUnico_Test",
                "Send",
                "GestioneAppartamenti_Send",
                "GestioneAppartamenti_FileUnico_Send",
            }:
                records = _values(root, "string")
                result_name = f"{operation}Result"
                _outcome(response, result_name, token_valid)
                result = _child(response, "result")
                valid_records = [record for record in records if record and "INVALID" not in record]
                _child(result, "SchedineValide", len(valid_records) if token_valid else 0)
                details = _child(result, "Dettaglio")
                for record in records:
                    ok = token_valid and bool(record) and "INVALID" not in record
                    _outcome(details, "EsitoOperazioneServizio", ok, "Schedina non valida")
                if token_valid and operation in {
                    "Send",
                    "GestioneAppartamenti_Send",
                    "GestioneAppartamenti_FileUnico_Send",
                }:
                    submission_id = runtime.state.next_id("alloggiati-submission")
                    resources["submissions"][submission_id] = {
                        "id": submission_id,
                        "utente": user,
                        "operation": operation,
                        "records": records,
                        "valid_records": len(valid_records),
                        "status": "accepted" if len(valid_records) == len(records) else "rejected",
                    }
            elif operation == "Tabella":
                _outcome(response, "TabellaResult", token_valid)
                table_type = _first(root, "tipo", "Luoghi")
                tables = {
                    "Luoghi": "codice;descrizione\n058091;ROMA\n015146;MILANO\n",
                    "Tipi_Documento": (
                        "codice;descrizione\nIDENT;CARTA IDENTITA\nPASOR;PASSAPORTO\n"
                    ),
                    "Tipi_Alloggiato": (
                        "codice;descrizione\n16;OSPITE SINGOLO\n17;CAPOFAMIGLIA\n"
                        "18;CAPOGRUPPO\n19;FAMILIARE\n20;MEMBRO GRUPPO\n"
                    ),
                    "TipoErrore": "codice;descrizione\n1;TOKEN NON VALIDO\n5;SCHEDINA NON VALIDA\n",
                    "ListaAppartamenti": "id;descrizione\n",
                }
                _child(response, "CSV", tables.get(table_type, ""))
            elif operation == "Ricevuta":
                _outcome(response, "RicevutaResult", token_valid)
                pdf = (
                    b"%PDF-1.4\n% Provider Lab Alloggiati receipt\n%%EOF\n" if token_valid else b""
                )
                _child(response, "PDF", base64.b64encode(pdf).decode("ascii"))
            elif operation == "GestioneAppartamenti_AggiungiAppartamento":
                apartment_id = (
                    runtime.state.next_id("alloggiati-apartment").rsplit("-", 1)[-1].lstrip("0")
                    if token_valid
                    else ""
                )
                if token_valid:
                    resources["apartments"][apartment_id] = {
                        "id": apartment_id,
                        "description": _first(root, "Descrizione"),
                        "municipality_code": _first(root, "ComuneCodice"),
                        "address": _first(root, "Indirizzo"),
                        "owner": _first(root, "Proprietario"),
                        "active": True,
                    }
                _outcome(
                    response,
                    "GestioneAppartamenti_AggiungiAppartamentoResult",
                    token_valid,
                    apartment_id if token_valid else "Token non valido",
                )
            elif operation == "GestioneAppartamenti_DisabilitaAppartamento":
                apartment_id = _first(root, "IdAppartamento")
                if apartment_id in resources["apartments"]:
                    resources["apartments"][apartment_id]["active"] = False
                _outcome(
                    response,
                    "GestioneAppartamenti_DisabilitaAppartamentoResult",
                    token_valid,
                )

        body = _xml(envelope)
        body_text = body.decode("utf-8")
        await capture.record(
            runtime,
            request,
            provider="alloggiatiweb",
            operation=operation_id,
            response_status=200,
            response_body=body_text,
            request_body=raw.decode("utf-8", errors="replace"),
            response_headers={"content-type": "text/xml; charset=utf-8"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        media_type = "application/soap+xml" if soap_ns == SOAP12_NS else "text/xml"
        return Response(body, media_type=media_type)

    return router
