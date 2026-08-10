def test_apify_stateful_happy_path_is_visible_in_traffic(clients):
    provider, management = clients

    started = provider.post(
        "/apify/v2/acts/scraper/runs?token=test",
        json={"searchStringsArray": ["ristoranti"], "lat": "41.9", "lng": "12.5"},
    )
    assert started.status_code == 201
    run = started.json()["data"]
    assert run["status"] == "READY"

    first_poll = provider.get(f"/apify/v2/actor-runs/{run['id']}?token=test").json()["data"]
    second_poll = provider.get(f"/apify/v2/actor-runs/{run['id']}?token=test").json()["data"]
    items = provider.get(f"/apify/v2/datasets/{run['defaultDatasetId']}/items?token=test").json()

    assert first_poll["status"] == "RUNNING"
    assert second_poll["status"] == "SUCCEEDED"
    assert [item["placeId"] for item in items] == [
        "synthetic-place-001",
        "synthetic-place-002",
    ]
    assert items[0]["location"] == {"lat": 41.8902, "lng": 12.4922}
    assert len(management.get("/api/traffic").json()) == 4


def test_apify_selects_dataset_shape_from_consumed_actor_input(clients):
    provider, _ = clients
    started = provider.post(
        "/apify/v2/acts/QGcJvQyG9NqMKTYPH/runs?token=test",
        json={
            "startUrls": [{"url": "https://www.booking.com/searchresults.html"}],
            "sortBy": "distance_from_search",
            "checkIn": "2026-09-01",
            "checkOut": "2026-09-02",
        },
    ).json()["data"]
    provider.get(f"/apify/v2/actor-runs/{started['id']}?token=test")
    provider.get(f"/apify/v2/actor-runs/{started['id']}?token=test")

    items = provider.get(
        f"/apify/v2/datasets/{started['defaultDatasetId']}/items?format=json&token=test"
    ).json()

    assert items[0]["name"] == "Synthetic Hotel Roma"
    assert items[0]["currency"] == "EUR"


def test_ordered_fault_is_exhausted_then_request_succeeds(clients):
    provider, management = clients
    created = management.post(
        "/api/faults",
        json={
            "provider": "apify",
            "operation": "start_actor",
            "times": 2,
            "effect": {"type": "http_error", "status": 503},
            "then": {"type": "normal"},
        },
    )
    assert created.status_code == 201

    results = [
        provider.post("/apify/v2/acts/demo/runs?token=test", json={}).status_code for _ in range(3)
    ]

    assert results == [503, 503, 201]
    assert management.get("/api/faults").json() == []
    traffic = list(reversed(management.get("/api/traffic").json()))
    assert [entry["attempt_number"] for entry in traffic] == [1, 2, 3]
    assert len({entry["matched_fault_rule"] for entry in traffic}) == 1


def test_apify_requires_provider_shaped_authentication(clients):
    provider, _ = clients
    response = provider.post("/apify/v2/acts/demo/runs", json={})
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication-error"
