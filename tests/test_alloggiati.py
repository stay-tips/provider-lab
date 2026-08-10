from xml.etree import ElementTree as ET

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SERVICE_NS = "AlloggiatiService"


def soap(operation: str, fields: str) -> str:
    return (
        f'<soap:Envelope xmlns:soap="{SOAP_NS}" xmlns:a="{SERVICE_NS}">'
        f"<soap:Body><a:{operation}>{fields}</a:{operation}></soap:Body></soap:Envelope>"
    )


def local_values(xml: str) -> dict[str, list[str]]:
    root = ET.fromstring(xml)
    values: dict[str, list[str]] = {}
    for element in root.iter():
        values.setdefault(element.tag.rsplit("}", 1)[-1], []).append(element.text or "")
    return values


def call(provider, operation: str, fields: str):
    return provider.post(
        "/alloggiati/service.asmx",
        content=soap(operation, fields),
        headers={
            "content-type": "text/xml; charset=utf-8",
            "soapaction": f'"AlloggiatiService/{operation}"',
        },
    )


def test_alloggiati_wsdl_token_send_receipt_and_tables(clients):
    provider, management = clients
    wsdl = provider.get("/alloggiati/service.asmx?wsdl")
    assert wsdl.status_code == 200
    assert all(operation in wsdl.text for operation in ("GenerateToken", "Send", "Ricevuta"))

    generated = call(
        provider,
        "GenerateToken",
        "<a:Utente>XX001234</a:Utente><a:Password>secret</a:Password><a:WsKey>key</a:WsKey>",
    )
    assert generated.status_code == 200
    token = local_values(generated.text)["token"][0]
    assert token.startswith("alloggiati-token-")

    auth = f"<a:Utente>XX001234</a:Utente><a:token>{token}</a:token>"
    tested = call(
        provider,
        "Test",
        auth + "<a:ElencoSchedine><a:string>VALID RECORD</a:string></a:ElencoSchedine>",
    )
    assert local_values(tested.text)["SchedineValide"] == ["1"]

    sent = call(
        provider,
        "Send",
        auth + "<a:ElencoSchedine><a:string>VALID RECORD</a:string></a:ElencoSchedine>",
    )
    assert local_values(sent.text)["esito"][0] == "true"

    table = call(provider, "Tabella", auth + "<a:tipo>Tipi_Alloggiato</a:tipo>")
    assert "16;OSPITE SINGOLO" in local_values(table.text)["CSV"][0]

    receipt = call(provider, "Ricevuta", auth + "<a:Data>2026-08-10T00:00:00</a:Data>")
    assert local_values(receipt.text)["PDF"][0]

    state = management.get("/api/providers/alloggiatiweb/state").json()
    assert len(state["tokens"]) == 1
    assert len(state["submissions"]) == 1


def test_alloggiati_apartment_lifecycle_and_invalid_token(clients):
    provider, _ = clients
    invalid = call(
        provider,
        "Authentication_Test",
        "<a:Utente>XX001234</a:Utente><a:token>invalid</a:token>",
    )
    assert local_values(invalid.text)["esito"] == ["false"]

    generated = call(
        provider,
        "GenerateToken",
        "<a:Utente>XX001234</a:Utente><a:Password>secret</a:Password><a:WsKey>key</a:WsKey>",
    )
    token = local_values(generated.text)["token"][0]
    auth = f"<a:Utente>XX001234</a:Utente><a:token>{token}</a:token>"
    registered = call(
        provider,
        "GestioneAppartamenti_AggiungiAppartamento",
        auth
        + "<a:Descrizione>Casa Test</a:Descrizione><a:ComuneCodice>058091</a:ComuneCodice>"
        + "<a:Indirizzo>Via Test 1</a:Indirizzo><a:Proprietario>Mario Rossi</a:Proprietario>",
    )
    apartment_id = local_values(registered.text)["ErroreDettaglio"][0]
    assert apartment_id == "1"

    disabled = call(
        provider,
        "GestioneAppartamenti_DisabilitaAppartamento",
        auth + f"<a:IdAppartamento>{apartment_id}</a:IdAppartamento>",
    )
    assert local_values(disabled.text)["esito"] == ["true"]
