# ruff: noqa: E501 -- WSDL fragments intentionally mirror the wire representation.

import base64
import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from provider_lab.runtime import Runtime

SOAP11_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SOAP12_NS = "http://www.w3.org/2003/05/soap-envelope"
SERVICE_NS = "AlloggiatiService"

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

RECORD_OPERATIONS = {
    "Test",
    "GestioneAppartamenti_Test",
    "GestioneAppartamenti_FileUnico_Test",
    "Send",
    "GestioneAppartamenti_Send",
    "GestioneAppartamenti_FileUnico_Send",
}
SEND_OPERATIONS = {
    "Send",
    "GestioneAppartamenti_Send",
    "GestioneAppartamenti_FileUnico_Send",
}
FILE_UNICO_OPERATIONS = {
    "GestioneAppartamenti_FileUnico_Test",
    "GestioneAppartamenti_FileUnico_Send",
}
SINGLE_APARTMENT_OPERATIONS = {
    "GestioneAppartamenti_Test",
    "GestioneAppartamenti_Send",
}


class SoapRequestError(ValueError):
    pass


@dataclass(frozen=True)
class SoapRequest:
    operation: str
    operation_id: str
    root: ET.Element
    soap_namespace: str

    @property
    def is_soap12(self) -> bool:
        return self.soap_namespace == SOAP12_NS


@dataclass(frozen=True)
class Outcome:
    success: bool
    code: str = ""
    description: str = ""
    detail: str = ""


OK = Outcome(True)
#: As the live service answers a wrong token (Authentication_Test, Test, Tabella; 2026-12-23).
INVALID_AUTH = Outcome(
    False, "9", "ERRORE_AUTENTICAZIONE", "Token non valido:Decrypt Token non riuscito"
)
ARRIVAL_ERROR = Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Data di Arrivo Errata")
#: Italian civil time for the arrival-date rule (CET/CEST without a tz database dependency).
ROME_WINTER, ROME_SUMMER = timedelta(hours=1), timedelta(hours=2)


def _local(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _first(root: ET.Element, name: str, default: str = "") -> str:
    return next(
        (element.text or default for element in root.iter() if _local(element) == name),
        default,
    )


def _values(root: ET.Element, name: str) -> list[str]:
    return [element.text or "" for element in root.iter() if _local(element) == name]


def parse_soap_request(raw: bytes) -> SoapRequest:
    root = ET.fromstring(raw)
    if root.tag == f"{{{SOAP11_NS}}}Envelope":
        namespace = SOAP11_NS
    elif root.tag == f"{{{SOAP12_NS}}}Envelope":
        namespace = SOAP12_NS
    else:
        raise SoapRequestError("Unsupported SOAP envelope")

    body = root.find(f"{{{namespace}}}Body")
    if body is None or len(body) != 1:
        raise SoapRequestError("SOAP Body must contain exactly one operation")
    operation = _local(body[0])
    if operation not in OPERATION_IDS:
        raise SoapRequestError(f"Unknown SOAP operation: {operation}")
    return SoapRequest(operation, OPERATION_IDS[operation], root, namespace)


def _q(name: str) -> str:
    return f"{{{SERVICE_NS}}}{name}"


def _child(parent: ET.Element, name: str, text: Any | None = None) -> ET.Element:
    element = ET.SubElement(parent, _q(name))
    if text is not None:
        element.text = str(text)
    return element


def _outcome(parent: ET.Element, name: str, outcome: Outcome) -> ET.Element:
    node = _child(parent, name)
    _child(node, "esito", str(outcome.success).lower())
    _child(node, "ErroreCod", outcome.code)
    _child(node, "ErroreDes", outcome.description)
    _child(node, "ErroreDettaglio", outcome.detail)
    return node


def _envelope(operation: str, soap_namespace: str) -> tuple[ET.Element, ET.Element]:
    envelope = ET.Element(f"{{{soap_namespace}}}Envelope")
    body = ET.SubElement(envelope, f"{{{soap_namespace}}}Body")
    return envelope, _child(body, f"{operation}Response")


def _xml(envelope: ET.Element) -> bytes:
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


def soap_fault(message: str, soap_namespace: str = SOAP11_NS) -> bytes:
    envelope = ET.Element(f"{{{soap_namespace}}}Envelope")
    body = ET.SubElement(envelope, f"{{{soap_namespace}}}Body")
    fault = ET.SubElement(body, f"{{{soap_namespace}}}Fault")
    ET.SubElement(fault, "faultcode").text = "Client"
    ET.SubElement(fault, "faultstring").text = message
    return _xml(envelope)


class ReferenceTables:
    """Loads the official CSV snapshots and exposes their Alloggiati SOAP representation."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or self._find_directory()
        self._rows = {
            name: self._read_csv(filename)
            for name, filename in {
                "comuni": "comuni.csv",
                "stati": "stati.csv",
                "documenti": "documenti.csv",
                "tipi": "tipo_alloggiato.csv",
                "errori": "tipo_errore.csv",
            }.items()
        }
        self.comuni = {row["Codice"]: row for row in self._rows["comuni"]}
        self.stati = {row["Codice"]: row for row in self._rows["stati"]}
        self.documenti = {row["Codice"]: row for row in self._rows["documenti"]}
        self.tipi_alloggiato = {row["Codice"]: row for row in self._rows["tipi"]}

    @staticmethod
    def _find_directory() -> Path:
        relative = Path("docs/alloggiati-web")
        candidates = [Path.cwd() / relative]
        candidates.extend(parent / relative for parent in Path(__file__).resolve().parents)
        for candidate in candidates:
            if (candidate / "comuni.csv").is_file():
                return candidate
        raise RuntimeError("AlloggiatiWeb reference tables not found in docs/alloggiati-web")

    def _read_csv(self, filename: str) -> list[dict[str, str]]:
        with (self.directory / filename).open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    @staticmethod
    def _csv(rows: list[dict[str, str]]) -> str:
        if not rows:
            return ""
        output = io.StringIO(newline="")
        writer = csv.DictWriter(
            output,
            fieldnames=list(rows[0]),
            delimiter=";",
            lineterminator="\r\n",
        )
        writer.writeheader()
        writer.writerows(rows)
        return output.getvalue()

    def get(self, table_type: str, apartments: dict[str, dict[str, Any]]) -> str | None:
        if table_type == "Luoghi":
            return self._csv(self._rows["comuni"] + self._rows["stati"])
        if table_type == "Tipi_Documento":
            return self._csv(self._rows["documenti"])
        if table_type == "Tipi_Alloggiato":
            return self._csv(self._rows["tipi"])
        if table_type == "TipoErrore":
            return self._csv(self._rows["errori"])
        if table_type == "ListaAppartamenti":
            rows = [
                {
                    "IDAPP": item["id"],
                    "Descrizione": item["description"],
                    "COMUNE": item["municipality"],
                    "PROV": item["province"],
                    "Indirizzo": item["address"],
                    "Proprietario": item["owner"],
                }
                for item in apartments.values()
                if item["active"]
            ]
            if not rows:
                rows = [
                    {
                        "IDAPP": "",
                        "Descrizione": "",
                        "COMUNE": "",
                        "PROV": "",
                        "Indirizzo": "",
                        "Proprietario": "",
                    }
                ]
                return self._csv(rows).split("\r\n", 1)[0] + "\r\n"
            return self._csv(rows)
        return None


class RecordValidator:
    """Validates the two fixed-width record layouts documented by AlloggiatiWeb."""

    ITALY_CODE = "100000100"

    def __init__(self, tables: ReferenceTables) -> None:
        self.tables = tables

    @staticmethod
    def italian_date(moment: datetime) -> date:
        """The calendar day in Italy: CEST from the last Sunday of March to the last of October."""

        def last_sunday(year: int, month: int) -> datetime:
            day = datetime(year, month + 1, 1, 1, tzinfo=moment.tzinfo) - timedelta(days=1)
            return day - timedelta(days=(day.weekday() + 1) % 7)

        summer = last_sunday(moment.year, 3) <= moment < last_sunday(moment.year, 10)
        return (moment + (ROME_SUMMER if summer else ROME_WINTER)).date()

    @staticmethod
    def _required(value: str, label: str) -> Outcome | None:
        if not value.strip():
            return Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", f"{label} obbligatorio")
        return None

    @staticmethod
    def _date(value: str, label: str) -> Outcome | None:
        try:
            datetime.strptime(value, "%d/%m/%Y")
        except ValueError:
            return Outcome(
                False,
                "12",
                "SCHEDINA_CAMPO_NON_CORRETTO",
                f"{label}: formato atteso gg/mm/aaaa",
            )
        return None

    def validate(
        self,
        record: str,
        *,
        file_unico: bool,
        apartments: dict[str, dict[str, Any]],
        user: str,
        today: date | None = None,
    ) -> Outcome:
        expected = 174 if file_unico else 168
        if len(record) != expected:
            # Live detail text, verified with Test() on 2026-12-23.
            return Outcome(False, "11", "SCHEDINA_FORMATO_NON_CORRETTO", "Dimensione Riga errata")

        fields = {
            "tipo": record[0:2],
            "arrivo": record[2:12],
            "giorni": record[12:14],
            "cognome": record[14:64],
            "nome": record[64:94],
            "sesso": record[94:95],
            "nascita": record[95:105],
            "comune": record[105:114],
            "provincia": record[114:116],
            "stato": record[116:125],
            "cittadinanza": record[125:134],
            "documento": record[134:139],
            "numero_documento": record[139:159],
            "rilascio": record[159:168],
            "appartamento": record[168:174] if file_unico else "",
        }
        for key, label in (
            ("tipo", "Tipo Alloggiato"),
            ("arrivo", "Data Arrivo"),
            ("giorni", "Numero Giorni di Permanenza"),
            ("cognome", "Cognome"),
            ("nome", "Nome"),
            ("sesso", "Sesso"),
            ("nascita", "Data Nascita"),
            ("stato", "Stato Nascita"),
            ("cittadinanza", "Cittadinanza"),
        ):
            if error := self._required(fields[key], label):
                return error

        tipo = fields["tipo"]
        if tipo not in self.tables.tipi_alloggiato:
            return Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Tipo Alloggiato non valido")
        if error := self._date(fields["arrivo"], "Data Arrivo"):
            return error
        # The live service accepts only today's or yesterday's arrival (Italian date).
        arrival = datetime.strptime(fields["arrivo"], "%d/%m/%Y").date()
        if today is not None and arrival not in {today, today - timedelta(days=1)}:
            return ARRIVAL_ERROR
        if error := self._date(fields["nascita"], "Data Nascita"):
            return error
        if not fields["giorni"].isdigit() or not 1 <= int(fields["giorni"]) <= 30:
            return Outcome(
                False,
                "12",
                "SCHEDINA_CAMPO_NON_CORRETTO",
                "Numero Giorni di Permanenza deve essere compreso tra 1 e 30",
            )
        if fields["sesso"] not in {"1", "2"}:
            return Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Sesso deve essere 1 o 2")
        if fields["stato"] not in self.tables.stati:
            return Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Stato Nascita non valido")
        if fields["cittadinanza"] not in self.tables.stati:
            return Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Cittadinanza non valida")

        born_in_italy = fields["stato"] == self.ITALY_CODE
        if born_in_italy:
            municipality = self.tables.comuni.get(fields["comune"])
            if municipality is None:
                return Outcome(
                    False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Comune Nascita non valido"
                )
            if fields["provincia"] != municipality["Provincia"]:
                return Outcome(
                    False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Provincia Nascita non valida"
                )
        elif fields["comune"].strip() or fields["provincia"].strip():
            return Outcome(
                False,
                "12",
                "SCHEDINA_CAMPO_NON_CORRETTO",
                "Comune e Provincia Nascita devono essere vuoti per nascita all'estero",
            )

        document_fields = ("documento", "numero_documento", "rilascio")
        if tipo in {"16", "17", "18"}:
            for key, label in zip(
                document_fields,
                ("Tipo Documento", "Numero Documento", "Luogo Rilascio Documento"),
                strict=True,
            ):
                if error := self._required(fields[key], label):
                    return error
            if fields["documento"] not in self.tables.documenti:
                return Outcome(
                    False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Tipo Documento non valido"
                )
            if (
                fields["rilascio"] not in self.tables.comuni
                and fields["rilascio"] not in self.tables.stati
            ):
                return Outcome(
                    False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Luogo Rilascio non valido"
                )
        elif any(fields[key].strip() for key in document_fields):
            return Outcome(
                False,
                "12",
                "SCHEDINA_CAMPO_NON_CORRETTO",
                "I dati documento devono essere vuoti per familiari e membri del gruppo",
            )

        if file_unico:
            apartment = apartments.get(fields["appartamento"])
            if not apartment or not apartment["active"] or apartment["utente"] != user:
                return Outcome(
                    False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Id Appartamento non valido"
                )
        return OK


class AlloggiatiService:
    """Deep module implementing the documented SOAP behaviour behind one interface."""

    def __init__(self, runtime: Runtime, tables: ReferenceTables | None = None) -> None:
        self.runtime = runtime
        self.tables = tables or ReferenceTables()
        self.validator = RecordValidator(self.tables)

    def _token_valid(self, resources: dict[str, Any], user: str, token: str) -> bool:
        stored = resources["tokens"].get(token)
        if not stored or stored["utente"] != user:
            return False
        return self.runtime.state.clock.now() < datetime.fromisoformat(stored["expires"])

    @staticmethod
    def _apartment_id(value: str) -> str:
        try:
            return f"{int(value):06d}"
        except ValueError:
            return ""

    async def execute(self, request: SoapRequest) -> bytes:
        envelope, response = _envelope(request.operation, request.soap_namespace)
        async with self.runtime.state.lock:
            resources = self.runtime.state.resources["alloggiatiweb"]
            user = _first(request.root, "Utente")
            token = _first(request.root, "token")
            authenticated = self._token_valid(resources, user, token)

            if request.operation == "GenerateToken":
                self._generate_token(request.root, response, resources, user)
            elif request.operation == "Authentication_Test":
                _outcome(
                    response, "Authentication_TestResult", OK if authenticated else INVALID_AUTH
                )
            elif request.operation in RECORD_OPERATIONS:
                self._records(request, response, resources, user, authenticated)
            elif request.operation == "Tabella":
                self._table(request.root, response, resources, user, authenticated)
            elif request.operation == "Ricevuta":
                self._receipt(request.root, response, resources, authenticated)
            elif request.operation == "GestioneAppartamenti_AggiungiAppartamento":
                self._add_apartment(request.root, response, resources, user, authenticated)
            elif request.operation == "GestioneAppartamenti_DisabilitaAppartamento":
                self._disable_apartment(request.root, response, resources, user, authenticated)
        return _xml(envelope)

    def _generate_token(
        self,
        root: ET.Element,
        response: ET.Element,
        resources: dict[str, Any],
        user: str,
    ) -> None:
        # Codes of the official TipoErrore table; a refusal carries no GenerateTokenResult.
        if not user:
            _outcome(response, "result", Outcome(False, "1", "UTENTE_INESISTENTE"))
            return
        if not _first(root, "Password"):
            _outcome(response, "result", Outcome(False, "4", "PASSWORD_NON_VALIDA"))
            return
        if not _first(root, "WsKey"):
            _outcome(response, "result", Outcome(False, "5", "WSKEY_NON_VALIDA"))
            return
        issued = self.runtime.state.clock.now()
        expires = issued + timedelta(hours=1)
        token = self.runtime.state.next_id("alloggiati-token")
        resources["tokens"][token] = {
            "id": token,
            "utente": user,
            "issued": issued.isoformat(),
            "expires": expires.isoformat(),
        }
        token_info = _child(response, "GenerateTokenResult")
        _child(token_info, "issued", issued.isoformat())
        _child(token_info, "expires", expires.isoformat())
        _child(token_info, "token", token)
        _outcome(response, "result", OK)

    def _records(
        self,
        request: SoapRequest,
        response: ET.Element,
        resources: dict[str, Any],
        user: str,
        authenticated: bool,
    ) -> None:
        operation_outcome = OK if authenticated else INVALID_AUTH
        if authenticated and request.operation in SINGLE_APARTMENT_OPERATIONS:
            apartment_id = self._apartment_id(_first(request.root, "IdAppartamento"))
            apartment = resources["apartments"].get(apartment_id)
            if not apartment or not apartment["active"] or apartment["utente"] != user:
                operation_outcome = Outcome(
                    False,
                    "12",
                    "SCHEDINA_CAMPO_NON_CORRETTO",
                    "Id Appartamento non valido",
                )

        _outcome(response, f"{request.operation}Result", operation_outcome)
        if not authenticated:
            # The live service answers a wrong token with the operation result only.
            return
        records = _values(request.root, "string")
        today = RecordValidator.italian_date(self.runtime.state.clock.now())
        outcomes = (
            [
                self.validator.validate(
                    record,
                    file_unico=request.operation in FILE_UNICO_OPERATIONS,
                    apartments=resources["apartments"],
                    user=user,
                    today=today,
                )
                for record in records
            ]
            if operation_outcome.success
            else [operation_outcome for _ in records]
        )
        result = _child(response, "result")
        valid_records = [
            record for record, outcome in zip(records, outcomes, strict=True) if outcome.success
        ]
        _child(result, "SchedineValide", len(valid_records))
        detail = _child(result, "Dettaglio")
        for outcome in outcomes:
            _outcome(detail, "EsitoOperazioneServizio", outcome)

        if request.operation in SEND_OPERATIONS and valid_records:
            submission_id = self.runtime.state.next_id("alloggiati-submission")
            today = self.runtime.state.clock.now().date().isoformat()
            resources["submissions"][submission_id] = {
                "id": submission_id,
                "utente": user,
                "operation": request.operation,
                "records": valid_records,
                "received_records": len(records),
                "accepted_records": len(valid_records),
                "submitted_at": self.runtime.state.clock.now().isoformat(),
                "status": "accepted",
            }
            receipt = resources["receipts"].setdefault(today, {"date": today, "records": 0})
            receipt["records"] += len(valid_records)

    def _table(
        self,
        root: ET.Element,
        response: ET.Element,
        resources: dict[str, Any],
        user: str,
        authenticated: bool,
    ) -> None:
        table_type = _first(root, "tipo")
        apartments = {
            key: item for key, item in resources["apartments"].items() if item["utente"] == user
        }
        csv_body = self.tables.get(table_type, apartments) if authenticated else None
        if not authenticated:
            outcome = INVALID_AUTH
        elif csv_body is None:
            outcome = Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "TipoTabella non valido")
        else:
            outcome = OK
        _outcome(response, "TabellaResult", outcome)
        _child(response, "CSV", csv_body or "")

    def _receipt(
        self,
        root: ET.Element,
        response: ET.Element,
        resources: dict[str, Any],
        authenticated: bool,
    ) -> None:
        requested_date: date | None = None
        try:
            requested_date = datetime.fromisoformat(
                _first(root, "Data").replace("Z", "+00:00")
            ).date()
        except ValueError:
            pass
        today = self.runtime.state.clock.now().date()
        days_ago = (today - requested_date).days if requested_date else 0
        receipt = resources["receipts"].get(requested_date.isoformat()) if requested_date else None
        if not authenticated:
            outcome = INVALID_AUTH
        elif requested_date is None:
            outcome = Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Data non valida")
        elif not 1 <= days_ago <= 30:
            outcome = Outcome(
                False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Data fuori dagli ultimi 30 giorni"
            )
        elif receipt is None:
            outcome = Outcome(False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Ricevuta non presente")
        else:
            outcome = OK
        _outcome(response, "RicevutaResult", outcome)
        pdf = b""
        if outcome.success and requested_date and receipt:
            pdf = (
                "%PDF-1.4\n"
                f"% AlloggiatiWeb receipt {requested_date.isoformat()} records={receipt['records']}\n"
                "%%EOF\n"
            ).encode()
        _child(response, "PDF", base64.b64encode(pdf).decode("ascii"))

    def _add_apartment(
        self,
        root: ET.Element,
        response: ET.Element,
        resources: dict[str, Any],
        user: str,
        authenticated: bool,
    ) -> None:
        municipality = self.tables.comuni.get(_first(root, "ComuneCodice"))
        required = all(
            _first(root, field).strip()
            for field in ("Descrizione", "ComuneCodice", "Indirizzo", "Proprietario")
        )
        if not authenticated:
            outcome = INVALID_AUTH
        elif not required or municipality is None:
            outcome = Outcome(
                False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Dati appartamento non validi"
            )
        else:
            sequence = self.runtime.state.next_id("alloggiati-apartment").rsplit("-", 1)[-1]
            apartment_id = f"{int(sequence):06d}"
            resources["apartments"][apartment_id] = {
                "id": apartment_id,
                "utente": user,
                "description": _first(root, "Descrizione"),
                "municipality_code": _first(root, "ComuneCodice"),
                "municipality": municipality["Descrizione"],
                "province": municipality["Provincia"],
                "address": _first(root, "Indirizzo"),
                "owner": _first(root, "Proprietario"),
                "active": True,
            }
            outcome = OK
        _outcome(response, "GestioneAppartamenti_AggiungiAppartamentoResult", outcome)

    def _disable_apartment(
        self,
        root: ET.Element,
        response: ET.Element,
        resources: dict[str, Any],
        user: str,
        authenticated: bool,
    ) -> None:
        apartment_id = self._apartment_id(_first(root, "IdAppartamento"))
        apartment = resources["apartments"].get(apartment_id)
        if not authenticated:
            outcome = INVALID_AUTH
        elif not apartment or not apartment["active"] or apartment["utente"] != user:
            outcome = Outcome(
                False, "12", "SCHEDINA_CAMPO_NON_CORRETTO", "Id Appartamento non valido"
            )
        else:
            apartment["active"] = False
            outcome = OK
        _outcome(response, "GestioneAppartamenti_DisabilitaAppartamentoResult", outcome)

    def wsdl(self, address: str) -> str:
        return _wsdl(address)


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
        "Tabella": [("Utente", "string"), ("token", "string"), ("tipo", "tns:TipoTabella")],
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

    def element(name: str, fields: list[tuple[str, str]]) -> str:
        children = "".join(
            f'<xsd:element name="{field}" type="{kind if kind.startswith("tns:") else f"xsd:{kind}"}" minOccurs="0" maxOccurs="1"/>'
            for field, kind in fields
        )
        return f'<xsd:element name="{name}"><xsd:complexType><xsd:sequence>{children}</xsd:sequence></xsd:complexType></xsd:element>'

    schema_elements: list[str] = []
    for operation in OPERATION_IDS:
        schema_elements.append(element(operation, request_fields[operation]))
        if operation == "GenerateToken":
            fields = [("GenerateTokenResult", "tns:TokenInfo"), ("result", "tns:Outcome")]
        elif operation in RECORD_OPERATIONS:
            fields = [(f"{operation}Result", "tns:Outcome"), ("result", "tns:RecordResult")]
        elif operation == "Tabella":
            fields = [("TabellaResult", "tns:Outcome"), ("CSV", "string")]
        elif operation == "Ricevuta":
            fields = [("RicevutaResult", "tns:Outcome"), ("PDF", "base64Binary")]
        else:
            fields = [(f"{operation}Result", "tns:Outcome")]
        schema_elements.append(element(f"{operation}Response", fields))

    table_values = "".join(
        f'<xsd:enumeration value="{value}"/>'
        for value in (
            "Luoghi",
            "Tipi_Documento",
            "Tipi_Alloggiato",
            "TipoErrore",
            "ListaAppartamenti",
        )
    )
    types = (
        '<types><xsd:schema elementFormDefault="qualified" targetNamespace="AlloggiatiService">'
        '<xsd:simpleType name="TipoTabella"><xsd:restriction base="xsd:string">'
        f"{table_values}</xsd:restriction></xsd:simpleType>"
        '<xsd:complexType name="Outcome"><xsd:sequence>'
        '<xsd:element name="esito" type="xsd:boolean"/>'
        '<xsd:element name="ErroreCod" type="xsd:string" minOccurs="0"/>'
        '<xsd:element name="ErroreDes" type="xsd:string" minOccurs="0"/>'
        '<xsd:element name="ErroreDettaglio" type="xsd:string" minOccurs="0"/>'
        "</xsd:sequence></xsd:complexType>"
        '<xsd:complexType name="TokenInfo"><xsd:sequence>'
        '<xsd:element name="issued" type="xsd:dateTime"/><xsd:element name="expires" type="xsd:dateTime"/><xsd:element name="token" type="xsd:string"/>'
        "</xsd:sequence></xsd:complexType>"
        '<xsd:complexType name="ArrayOfString"><xsd:sequence><xsd:element name="string" type="xsd:string" minOccurs="0" maxOccurs="unbounded"/></xsd:sequence></xsd:complexType>'
        '<xsd:complexType name="ArrayOfOutcome"><xsd:sequence><xsd:element name="EsitoOperazioneServizio" type="tns:Outcome" minOccurs="0" maxOccurs="unbounded"/></xsd:sequence></xsd:complexType>'
        '<xsd:complexType name="RecordResult"><xsd:sequence><xsd:element name="SchedineValide" type="xsd:int"/><xsd:element name="Dettaglio" type="tns:ArrayOfOutcome" minOccurs="0"/></xsd:sequence></xsd:complexType>'
        f"{''.join(schema_elements)}</xsd:schema></types>"
    )
    messages = "".join(
        f'<message name="{operation}SoapIn"><part name="parameters" element="tns:{operation}"/></message><message name="{operation}SoapOut"><part name="parameters" element="tns:{operation}Response"/></message>'
        for operation in OPERATION_IDS
    )
    port_operations = "".join(
        f'<operation name="{operation}"><input message="tns:{operation}SoapIn"/><output message="tns:{operation}SoapOut"/></operation>'
        for operation in OPERATION_IDS
    )

    def binding(name: str, prefix: str) -> str:
        operations = "".join(
            f'<operation name="{operation}"><{prefix}:operation soapAction="AlloggiatiService/{operation}" style="document"/><input><{prefix}:body use="literal"/></input><output><{prefix}:body use="literal"/></output></operation>'
            for operation in OPERATION_IDS
        )
        return f'<binding name="{name}" type="tns:ServiceSoap"><{prefix}:binding transport="http://schemas.xmlsoap.org/soap/http"/>{operations}</binding>'

    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<definitions xmlns="http://schemas.xmlsoap.org/wsdl/" xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/" xmlns:soap12="http://schemas.xmlsoap.org/wsdl/soap12/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:tns="AlloggiatiService" targetNamespace="AlloggiatiService">'
        f'{types}{messages}<portType name="ServiceSoap">{port_operations}</portType>'
        f"{binding('ServiceSoap', 'soap')}{binding('ServiceSoap12', 'soap12')}"
        '<service name="Service">'
        f'<port name="ServiceSoap" binding="tns:ServiceSoap"><soap:address location="{address}"/></port>'
        f'<port name="ServiceSoap12" binding="tns:ServiceSoap12"><soap12:address location="{address}"/></port>'
        "</service></definitions>"
    )
