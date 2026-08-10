def test_health_and_openapi_are_independent(clients):
    provider, management = clients

    assert provider.get("/health").json() == {"status": "ready", "surface": "provider"}
    health = management.get("/api/health")
    assert health.status_code == 200
    assert health.json()["providers"] == [
        "apify",
        "channex",
        "openapi-sdi",
        "turismo5",
        "stripe",
        "alloggiatiweb",
        "openapi-esignature",
        "airroi",
        "istat",
        "paypal",
        "klarna",
        "heylight",
        "monerium",
        "mollie",
        "ciaobooking",
        "twilio",
        "meta-whatsapp",
        "slack",
        "anthropic",
        "dashscope",
        "deepl",
        "github",
        "pinata",
        "backblaze-b2",
        "camino",
        "external-crm",
    ]
    providers = management.get("/api/providers").json()
    assert len(providers) == 26
    assert all(provider["readiness"] == "ready" for provider in providers)

    schema = management.get("/api/openapi.json").json()
    assert "/api/reset" in schema["paths"]
    assert "/apify/v2/acts/{actor_id}/runs" not in schema["paths"]


def test_csv_import_is_atomic(clients):
    _, management = clients
    original = management.get("/api/datasets/apify/google_places").json()

    invalid = management.post(
        "/api/datasets/apify/google_places/import?mode=replace",
        content="id,name\n,Synthetic invalid\n",
        headers={"content-type": "text/csv"},
    )

    assert invalid.status_code == 422
    assert management.get("/api/datasets/apify/google_places").json() == original


def test_reset_restores_clock_and_identifier_sequence(clients):
    provider, management = clients
    first = provider.post("/apify/v2/acts/demo/runs?token=test", json={}).json()["data"]
    management.put("/api/clock", json={"now": "2030-05-04T12:00:00Z"})

    assert management.post("/api/reset").status_code == 200
    second = provider.post("/apify/v2/acts/demo/runs?token=test", json={}).json()["data"]

    assert first["id"] == second["id"] == "run-000001"
    assert management.get("/api/clock").json()["now"] == "2026-01-01T00:00:00Z"
