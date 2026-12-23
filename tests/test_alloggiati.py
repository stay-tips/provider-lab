from xml.etree import ElementTree as ET

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SOAP12_NS = "http://www.w3.org/2003/05/soap-envelope"
SERVICE_NS = "AlloggiatiService"
USER = "XX001234"


def soap(operation: str, fields: str, namespace: str = SOAP_NS) -> str:
    return (
        f'<soap:Envelope xmlns:soap="{namespace}" xmlns:a="{SERVICE_NS}">'
        f"<soap:Body><a:{operation}>{fields}</a:{operation}></soap:Body></soap:Envelope>"
    )


def local_values(xml: str) -> dict[str, list[str]]:
    root = ET.fromstring(xml)
    values: dict[str, list[str]] = {}
    for element in root.iter():
        values.setdefault(element.tag.rsplit("}", 1)[-1], []).append(element.text or "")
    return values


def call(provider, operation: str, fields: str, namespace: str = SOAP_NS):
    return provider.post(
        "/alloggiati/service.asmx",
        content=soap(operation, fields, namespace),
        headers={
            "content-type": (
                "application/soap+xml; charset=utf-8"
                if namespace == SOAP12_NS
                else "text/xml; charset=utf-8"
            ),
            "soapaction": f'"AlloggiatiService/{operation}"',
        },
    )


def token(provider) -> str:
    generated = call(
        provider,
        "GenerateToken",
        f"<a:Utente>{USER}</a:Utente><a:Password>secret</a:Password><a:WsKey>key</a:WsKey>",
    )
    assert generated.status_code == 200
    return local_values(generated.text)["token"][0]


def auth(value: str) -> str:
    return f"<a:Utente>{USER}</a:Utente><a:token>{value}</a:token>"


def fixed(value: str, width: int) -> str:
    assert len(value) <= width
    return value.ljust(width)


def record(*, sex: str = "1", apartment_id: str = "") -> str:
    value = "".join(
        (
            "16",
            "01/01/2026",
            "03",
            fixed("ROSSI", 50),
            fixed("MARIO", 30),
            sex,
            "01/01/1990",
            "412058091",
            "RM",
            "100000100",
            "100000100",
            "IDENT",
            fixed("AB12345", 20),
            "412058091",
            apartment_id,
        )
    )
    assert len(value) == 168 + len(apartment_id)
    return value


def add_apartment(provider, token_value: str) -> str:
    added = call(
        provider,
        "GestioneAppartamenti_AggiungiAppartamento",
        auth(token_value)
        + "<a:Descrizione>Casa Test</a:Descrizione>"
        + "<a:ComuneCodice>412058091</a:ComuneCodice>"
        + "<a:Indirizzo>Via Test 1</a:Indirizzo>"
        + "<a:Proprietario>Mario Rossi</a:Proprietario>",
    )
    assert local_values(added.text)["esito"] == ["true"]
    apartments = call(
        provider,
        "Tabella",
        auth(token_value) + "<a:tipo>ListaAppartamenti</a:tipo>",
    )
    csv_body = local_values(apartments.text)["CSV"][0]
    assert "000001;Casa Test;ROMA;RM;Via Test 1;Mario Rossi" in csv_body
    return "000001"


def test_wsdl_token_send_receipt_and_official_tables(clients):
    provider, management = clients
    wsdl = provider.get("/alloggiati/service.asmx?wsdl")
    assert wsdl.status_code == 200
    assert all(operation in wsdl.text for operation in ("GenerateToken", "Send", "Ricevuta"))
    assert "ServiceSoap12" in wsdl.text
    assert '<xsd:enumeration value="ListaAppartamenti"' in wsdl.text

    token_value = token(provider)
    tested = call(
        provider,
        "Test",
        auth(token_value) + f"<a:ElencoSchedine><a:string>{record()}</a:string></a:ElencoSchedine>",
    )
    assert local_values(tested.text)["SchedineValide"] == ["1"]

    sent = call(
        provider,
        "Send",
        auth(token_value) + f"<a:ElencoSchedine><a:string>{record()}</a:string></a:ElencoSchedine>",
    )
    assert local_values(sent.text)["esito"] == ["true", "true"]

    table = call(provider, "Tabella", auth(token_value) + "<a:tipo>Tipi_Alloggiato</a:tipo>")
    table_csv = local_values(table.text)["CSV"][0]
    # XML parsers normalize CRLF in element text, while the SOAP wire body contains CRLF.
    assert table_csv.startswith("Codice;Descrizione\n")
    assert "16;OSPITE SINGOLO" in table_csv

    management.put("/api/clock", json={"now": "2026-01-02T00:00:00Z"})
    receipt_token = token(provider)
    receipt = call(
        provider, "Ricevuta", auth(receipt_token) + "<a:Data>2026-01-01T00:00:00Z</a:Data>"
    )
    receipt_values = local_values(receipt.text)
    assert receipt_values["esito"] == ["true"]
    assert receipt_values["PDF"][0].startswith("JVBERi0")

    state = management.get("/api/providers/alloggiatiweb/state").json()
    assert len(state["tokens"]) == 2
    assert len(state["submissions"]) == 1
    assert state["submissions"]["alloggiati-submission-000001"]["accepted_records"] == 1
    assert state["receipts"]["2026-01-01"]["records"] == 1


def test_record_validation_reports_official_format_and_field_errors(clients):
    provider, management = clients
    token_value = token(provider)
    tested = call(
        provider,
        "Send",
        auth(token_value)
        + "<a:ElencoSchedine>"
        + "<a:string>too short</a:string>"
        + f"<a:string>{record(sex='X')}</a:string>"
        + f"<a:string>{record()}</a:string>"
        + "</a:ElencoSchedine>",
    )
    values = local_values(tested.text)
    assert values["SchedineValide"] == ["1"]
    assert values["ErroreCod"] == ["", "11", "12", ""]
    assert values["ErroreDettaglio"][1] == "Dimensione Riga errata"
    assert values["ErroreDettaglio"][2] == "Sesso deve essere 1 o 2"

    state = management.get("/api/providers/alloggiatiweb/state").json()
    submission = state["submissions"]["alloggiati-submission-000001"]
    assert submission["received_records"] == 3
    assert submission["accepted_records"] == 1
    assert submission["records"] == [record()]


def test_apartment_lifecycle_file_unico_and_invalid_or_expired_token(clients):
    provider, management = clients
    invalid = call(provider, "Authentication_Test", auth("invalid"), SOAP12_NS)
    assert invalid.headers["content-type"].startswith("application/soap+xml")
    assert local_values(invalid.text)["esito"] == ["false"]

    token_value = token(provider)
    apartment_id = add_apartment(provider, token_value)
    file_record = record(apartment_id=apartment_id)
    sent = call(
        provider,
        "GestioneAppartamenti_FileUnico_Send",
        auth(token_value)
        + f"<a:ElencoSchedine><a:string>{file_record}</a:string></a:ElencoSchedine>",
    )
    assert local_values(sent.text)["SchedineValide"] == ["1"]

    disabled = call(
        provider,
        "GestioneAppartamenti_DisabilitaAppartamento",
        auth(token_value) + f"<a:IdAppartamento>{apartment_id}</a:IdAppartamento>",
    )
    assert local_values(disabled.text)["esito"] == ["true"]

    rejected = call(
        provider,
        "GestioneAppartamenti_FileUnico_Test",
        auth(token_value)
        + f"<a:ElencoSchedine><a:string>{file_record}</a:string></a:ElencoSchedine>",
    )
    assert local_values(rejected.text)["ErroreDettaglio"][-1] == "Id Appartamento non valido"

    management.put("/api/clock", json={"now": "2026-01-01T01:00:00Z"})
    expired = call(provider, "Authentication_Test", auth(token_value))
    assert local_values(expired.text)["ErroreDes"] == ["ERRORE_AUTENTICAZIONE"]
    assert local_values(expired.text)["ErroreCod"] == ["9"]


def test_invalid_soap_body_returns_fault(clients):
    provider, _ = clients
    response = provider.post(
        "/alloggiati/service.asmx",
        content=soap("Unknown", ""),
        headers={"content-type": "text/xml"},
    )
    assert response.status_code == 500
    assert local_values(response.text)["faultcode"] == ["Client"]


ALL_OPERATIONS = (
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
)


def test_wsdl_exposes_all_operations_for_soap11_and_soap12(clients):
    provider, _ = clients
    wsdl = ET.fromstring(provider.get("/alloggiati/service.asmx?wsdl").text)
    wsdl_ns = "http://schemas.xmlsoap.org/wsdl/"
    bindings = {
        binding.get("name"): {
            operation.get("name") for operation in binding.findall(f"{{{wsdl_ns}}}operation")
        }
        for binding in wsdl.findall(f"{{{wsdl_ns}}}binding")
    }
    assert bindings == {
        "ServiceSoap": set(ALL_OPERATIONS),
        "ServiceSoap12": set(ALL_OPERATIONS),
    }


def test_every_operation_answers_in_soap11_and_soap12(clients):
    provider, _ = clients
    for namespace, media_type in ((SOAP_NS, "text/xml"), (SOAP12_NS, "application/soap+xml")):
        generated = call(
            provider,
            "GenerateToken",
            f"<a:Utente>{USER}</a:Utente><a:Password>p</a:Password><a:WsKey>k</a:WsKey>",
            namespace,
        )
        token_value = local_values(generated.text)["token"][0]
        apartment = call(
            provider,
            "GestioneAppartamenti_AggiungiAppartamento",
            auth(token_value)
            + "<a:Descrizione>Casa</a:Descrizione><a:ComuneCodice>412058091</a:ComuneCodice>"
            + "<a:Indirizzo>Via 1</a:Indirizzo><a:Proprietario>Mario</a:Proprietario>",
            namespace,
        )
        assert local_values(apartment.text)["esito"] == ["true"]
        listing = call(
            provider, "Tabella", auth(token_value) + "<a:tipo>ListaAppartamenti</a:tipo>", namespace
        )
        apartment_id = local_values(listing.text)["CSV"][0].splitlines()[-1].split(";")[0]
        fields = {
            "GenerateToken": (
                f"<a:Utente>{USER}</a:Utente><a:Password>p</a:Password><a:WsKey>k</a:WsKey>"
            ),
            "Authentication_Test": auth(token_value),
            "Test": auth(token_value) + f"<a:ElencoSchedine><a:string>{record()}</a:string>"
            "</a:ElencoSchedine>",
            "GestioneAppartamenti_Test": auth(token_value)
            + f"<a:ElencoSchedine><a:string>{record()}</a:string></a:ElencoSchedine>"
            + f"<a:IdAppartamento>{apartment_id}</a:IdAppartamento>",
            "GestioneAppartamenti_FileUnico_Test": auth(token_value)
            + f"<a:ElencoSchedine><a:string>{record(apartment_id=apartment_id)}</a:string>"
            "</a:ElencoSchedine>",
            "Send": auth(token_value) + f"<a:ElencoSchedine><a:string>{record()}</a:string>"
            "</a:ElencoSchedine>",
            "GestioneAppartamenti_Send": auth(token_value)
            + f"<a:ElencoSchedine><a:string>{record()}</a:string></a:ElencoSchedine>"
            + f"<a:IdAppartamento>{apartment_id}</a:IdAppartamento>",
            "GestioneAppartamenti_FileUnico_Send": auth(token_value)
            + f"<a:ElencoSchedine><a:string>{record(apartment_id=apartment_id)}</a:string>"
            "</a:ElencoSchedine>",
            "Tabella": auth(token_value) + "<a:tipo>Tipi_Documento</a:tipo>",
            "Ricevuta": auth(token_value) + "<a:Data>2025-12-31T00:00:00Z</a:Data>",
            "GestioneAppartamenti_AggiungiAppartamento": auth(token_value)
            + "<a:Descrizione>Altra</a:Descrizione><a:ComuneCodice>412058091</a:ComuneCodice>"
            + "<a:Indirizzo>Via 2</a:Indirizzo><a:Proprietario>Mario</a:Proprietario>",
            "GestioneAppartamenti_DisabilitaAppartamento": auth(token_value)
            + f"<a:IdAppartamento>{apartment_id}</a:IdAppartamento>",
        }
        for operation in ALL_OPERATIONS:
            response = call(provider, operation, fields[operation], namespace)
            assert response.status_code == 200, operation
            assert response.headers["content-type"].startswith(media_type), operation
            root = ET.fromstring(response.text)
            assert root.tag == f"{{{namespace}}}Envelope", operation
            body = root.find(f"{{{namespace}}}Body")
            assert body[0].tag == f"{{{SERVICE_NS}}}{operation}Response", operation
            outcomes = local_values(response.text)["esito"]
            # Ricevuta has no submissions on 2025-12-31: only a business error is expected.
            expected = "false" if operation == "Ricevuta" else "true"
            assert outcomes[0] == expected, (operation, response.text)


def test_live_verified_answers(clients):
    """Behaviour compared with the live service on 2026-12-23 (STA-51, scripts/verify_live.py)."""
    provider, management = clients
    refused = call(provider, "GenerateToken", f"<a:Utente>{USER}</a:Utente><a:WsKey>k</a:WsKey>")
    values = local_values(refused.text)
    assert "GenerateTokenResult" not in values
    assert (values["ErroreCod"], values["ErroreDes"]) == (["4"], ["PASSWORD_NON_VALIDA"])

    elenco = f"<a:ElencoSchedine><a:string>{record()}</a:string></a:ElencoSchedine>"
    wrong_token = local_values(call(provider, "Test", auth("wrong") + elenco).text)
    assert wrong_token["ErroreCod"] == ["9"]
    assert "result" not in wrong_token

    # Arrival 01/01/2026: accepted today and tomorrow (Italian date), refused afterwards.
    management.put("/api/clock", json={"now": "2026-01-02T12:00:00Z"})
    token_value = token(provider)
    assert local_values(call(provider, "Test", auth(token_value) + elenco).text)[
        "SchedineValide"
    ] == ["1"]
    management.put("/api/clock", json={"now": "2026-01-02T23:30:00Z"})  # 03/01 in Italy
    token_value = token(provider)
    late = local_values(call(provider, "Test", auth(token_value) + elenco).text)
    assert late["SchedineValide"] == ["0"]
    assert late["ErroreDettaglio"][-1] == "Data di Arrivo Errata"

    errors = call(provider, "Tabella", auth(token_value) + "<a:tipo>TipoErrore</a:tipo>")
    assert "9;ERRORE_AUTENTICAZIONE" in local_values(errors.text)["CSV"][0]
