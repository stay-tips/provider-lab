import base64


def test_esignature_session_status_and_document(clients):
    provider, management = clients
    headers = {"authorization": "Bearer synthetic"}
    created = provider.post(
        "/esignature/EU-SES",
        headers=headers,
        json={
            "title": "Synthetic contract",
            "inputDocuments": base64.b64encode(b"%PDF synthetic").decode(),
            "signers": [
                {
                    "name": "Mario",
                    "surname": "Rossi",
                    "email": "mario@example.invalid",
                    "authentication": "email",
                    "language": "it",
                }
            ],
            "callback": {"url": "http://127.0.0.1:1/webhooks/esignature"},
        },
    )

    assert created.status_code == 201
    session = created.json()["data"]
    assert session["status"] == "PENDING"
    assert session["signers"][0]["url"]

    status = provider.get(f"/esignature/signatures/{session['id']}/detail", headers=headers)
    assert status.status_code == 200
    assert status.json()["status"] == "DONE"
    assert status.json()["signedDocumentUrl"].endswith(f"/{session['id']}/signed")

    document = provider.get(f"/esignature/documents/{session['id']}/signed", headers=headers)
    assert document.status_code == 200
    assert document.headers["content-type"].startswith("application/pdf")
    assert document.content.startswith(b"%PDF")

    state = management.get("/api/providers/openapi-esignature/state").json()
    assert state["documents"][session["id"]]["status"] == "signed"
    assert len(management.get("/api/callbacks?provider=openapi-esignature").json()) == 1


def test_esignature_requires_bearer_token(clients):
    provider, _ = clients
    assert provider.post("/esignature/EU-SES", json={}).status_code == 401
