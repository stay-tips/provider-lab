import base64

import pytest


@pytest.mark.parametrize(
    ("provider_id", "operation", "method", "path", "headers", "payload"),
    [
        (
            "channex",
            "list_properties",
            "get",
            "/channex/api/v1/properties",
            {"user-api-key": "synthetic"},
            None,
        ),
        (
            "openapi-sdi",
            "get_credit",
            "get",
            "/sdi/oauth/credit",
            {"authorization": "Basic " + base64.b64encode(b"dev:key").decode()},
            None,
        ),
        ("turismo5", "get_wsdl", "get", "/turismo5/service?wsdl", {}, None),
        (
            "stripe",
            "create_customer",
            "post",
            "/stripe/v1/customers",
            {"authorization": "Bearer sk_test_synthetic"},
            {"email": "guest@example.invalid"},
        ),
        ("alloggiatiweb", "get_wsdl", "get", "/alloggiati/service.asmx?wsdl", {}, None),
        (
            "openapi-esignature",
            "create_session",
            "post",
            "/esignature/EU-SES",
            {"authorization": "Bearer synthetic", "content-type": "application/json"},
            {"inputDocuments": "UERG", "signers": [{"email": "guest@example.invalid"}]},
        ),
        (
            "airroi",
            "search_markets",
            "get",
            "/airroi/v1/markets/search?query=Roma",
            {"x-api-key": "synthetic"},
            None,
        ),
        ("istat", "download_comuni", "get", "/istat/comuni.csv", {}, None),
    ],
)
def test_fault_sequence_is_available_for_every_provider(
    clients, provider_id, operation, method, path, headers, payload
):
    provider, management = clients
    created = management.post(
        "/api/faults",
        json={
            "provider": provider_id,
            "operation": operation,
            "times": 1,
            "effect": {"type": "http_error", "status": 503},
            "then": {"type": "normal"},
        },
    )
    assert created.status_code == 201

    call = getattr(provider, method)
    kwargs = {"headers": headers}
    if payload:
        if headers.get("content-type") == "application/json":
            kwargs["json"] = payload
        else:
            kwargs["data"] = payload
    first = call(path, **kwargs)
    second = call(path, **kwargs)

    assert first.status_code == 503
    assert second.status_code < 400
