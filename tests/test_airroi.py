import pytest

AIRROI_CALLS = [
    ("post", "/airroi/v1/calculator/estimate", {"lat": 41.9, "lng": 12.5, "bedrooms": 2}),
    ("get", "/airroi/v1/markets/lookup?lat=41.9&lng=12.5", None),
    ("get", "/airroi/v1/markets/search?query=Roma", None),
    ("post", "/airroi/v1/markets/summary", {"market": {"locality": "Rome"}}),
    ("post", "/airroi/v1/markets/metrics/all", {"market": {"locality": "Rome"}}),
    ("post", "/airroi/v1/markets/metrics/occupancy", {"market": {"locality": "Rome"}}),
    (
        "post",
        "/airroi/v1/markets/metrics/average-daily-rate",
        {"market": {"locality": "Rome"}},
    ),
    ("post", "/airroi/v1/markets/metrics/revpar", {"market": {"locality": "Rome"}}),
    ("post", "/airroi/v1/markets/metrics/revenue", {"market": {"locality": "Rome"}}),
    (
        "post",
        "/airroi/v1/markets/metrics/booking-lead-time",
        {"market": {"locality": "Rome"}},
    ),
    (
        "post",
        "/airroi/v1/markets/metrics/length-of-stay",
        {"market": {"locality": "Rome"}},
    ),
    (
        "post",
        "/airroi/v1/markets/metrics/active-listings",
        {"market": {"locality": "Rome"}},
    ),
    (
        "post",
        "/airroi/v1/markets/metrics/future/pacing",
        {"market": {"locality": "Rome"}},
    ),
    ("get", "/airroi/v1/listings?id=airroi-listing-001", None),
    (
        "get",
        "/airroi/v1/listings/comparables?latitude=41.9&longitude=12.5&bedrooms=2",
        None,
    ),
    ("post", "/airroi/v1/listings/batch", {"listing_ids": ["airroi-listing-001"]}),
    ("post", "/airroi/v1/listings/search/market", {"market": {"locality": "Rome"}}),
    ("post", "/airroi/v1/listings/search/radius", {"latitude": 41.9, "longitude": 12.5}),
    ("get", "/airroi/v1/listings/metrics/all?id=airroi-listing-001", None),
    ("get", "/airroi/v1/listings/future/rates?id=airroi-listing-001", None),
]


@pytest.mark.parametrize(("method", "path", "payload"), AIRROI_CALLS)
def test_all_consumed_airroi_endpoints(clients, method, path, payload):
    provider, _ = clients
    call = getattr(provider, method)
    kwargs = {"headers": {"x-api-key": "synthetic"}}
    if payload is not None:
        kwargs["json"] = payload
    response = call(path, **kwargs)
    assert response.status_code == 200, response.text
    assert response.json()


def test_airroi_auth_and_state(clients):
    provider, management = clients
    assert provider.get("/airroi/v1/markets/search?query=Roma").status_code == 401

    response = provider.get(
        "/airroi/v1/markets/search?query=Roma", headers={"x-api-key": "synthetic"}
    )
    assert response.json()["entries"][0]["locality"] == "Rome"
    state = management.get("/api/providers/airroi/state").json()
    assert state["requests"][-1]["operation"] == "search_markets"
