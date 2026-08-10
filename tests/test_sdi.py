import base64

BEARER = {"authorization": "Bearer synthetic"}
BASIC = {"authorization": "Basic " + base64.b64encode(b"dev:key").decode()}


def test_sdi_activation_submission_status_and_callback(clients):
    provider, management = clients
    assert (
        provider.post(
            "/sdi/oauth/token", headers=BASIC, json={"scopes": ["*:sdi.openapi.it/*"]}
        ).status_code
        == 201
    )
    assert provider.get("/sdi/oauth/credit", headers=BASIC).status_code == 200

    activated = provider.post(
        "/sdi/business_registry_configurations",
        headers=BEARER,
        json={"fiscal_id": "IT01234567890", "email": "synthetic@example.invalid"},
    )
    assert activated.status_code == 201
    assert (
        provider.get("/sdi/business_registry_configurations/IT01234567890", headers=BEARER).json()[
            "status"
        ]
        == "active"
    )

    provider.post(
        "/sdi/api_configurations",
        headers=BEARER,
        json={
            "fiscal_id": "IT01234567890",
            "callbacks": [{"event": "customer-invoice", "url": "http://api.invalid/webhooks/sdi"}],
        },
    )
    submitted = provider.post(
        "/sdi/invoices",
        headers={**BEARER, "content-type": "application/xml"},
        content="<FatturaElettronica/>",
    )
    invoice_id = submitted.json()["data"]["uuid"]
    status = provider.get(f"/sdi/invoices?uuid={invoice_id}", headers=BEARER).json()
    notifications = provider.get(f"/sdi/invoices_notifications/{invoice_id}", headers=BEARER).json()

    assert status["data"][0]["marking"] == "delivered"
    assert notifications["data"][0]["type"] == "delivery-receipt"
    assert len(management.get("/api/callbacks").json()) == 1
