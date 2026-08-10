AUTH = {"authorization": "Bearer synthetic"}
API_KEY = {"x-api-key": "synthetic"}


def test_github_commit_raw_content_and_dispatch(clients):
    provider, _ = clients
    commits = provider.get("/github/api/repos/stay-tips/knowledge-base/commits", headers=AUTH)
    assert commits.status_code == 200
    sha = commits.json()[0]["sha"]
    detail = provider.get(f"/github/api/repos/stay-tips/knowledge-base/commits/{sha}", headers=AUTH)
    assert detail.json()["files"][0]["filename"] == "guides/welcome.md"
    raw = provider.get("/github/raw/stay-tips/knowledge-base/main/guides/welcome.md", headers=AUTH)
    assert raw.status_code == 200
    assert raw.text.startswith("# Synthetic welcome guide")
    searched = provider.get(
        "/github/api/search/code",
        params={"q": "welcome repo:stay-tips/knowledge-base", "per_page": 5},
    )
    assert searched.status_code == 200
    assert searched.json()["items"][0]["path"] == "guides/welcome.md"
    dispatched = provider.post(
        "/github/api/repos/staytips/property-website/dispatches",
        headers=AUTH,
        json={"event_type": "property_updated", "client_payload": {"property_slug": "demo"}},
    )
    assert dispatched.status_code == 204


def test_pinata_file_and_json_pinning(clients):
    provider, _ = clients
    headers = {"pinata_api_key": "synthetic", "pinata_secret_api_key": "secret"}
    file_pin = provider.post(
        "/pinata/pinning/pinFileToIPFS",
        headers=headers,
        files={"file": ("badge.svg", b"<svg />", "image/svg+xml")},
    )
    assert file_pin.status_code == 200
    assert file_pin.json()["IpfsHash"].startswith("Qm")
    json_pin = provider.post(
        "/pinata/pinning/pinJSONToIPFS",
        headers=headers,
        json={"pinataContent": {"name": "Synthetic badge"}},
    )
    assert json_pin.json()["IpfsHash"].startswith("Qm")


def test_backblaze_s3_object_lifecycle(clients):
    provider, management = clients
    signed = {"authorization": "AWS4-HMAC-SHA256 Credential=synthetic"}
    uploaded = provider.put(
        "/b2/stay-tips-documents/contracts/demo.pdf",
        headers={**signed, "content-type": "application/pdf"},
        content=b"%PDF-1.4 synthetic",
    )
    assert uploaded.status_code == 200
    state = management.get("/api/providers/backblaze-b2/state")
    assert state.status_code == 200
    assert state.json()["objects"]["stay-tips-documents/contracts/demo.pdf"]["size"] == 18
    downloaded = provider.get(
        "/b2/stay-tips-documents/contracts/demo.pdf?X-Amz-Signature=synthetic"
    )
    assert downloaded.content == b"%PDF-1.4 synthetic"
    deleted = provider.delete("/b2/stay-tips-documents/contracts/demo.pdf", headers=signed)
    assert deleted.status_code == 204
    assert management.get("/api/providers/backblaze-b2").json()["counts"]["objects"] == 0


def test_camino_wallet_and_mint_flows(clients):
    provider, _ = clients
    address = "0x1234567890abcdef"
    nonce = provider.get(f"/camino/api/v1/wallet-auth/nonce?address={address}", headers=API_KEY)
    assert nonce.status_code == 200
    verification = provider.post(
        "/camino/api/v1/wallet-auth/verify",
        headers=API_KEY,
        json={"address": address, "message": nonce.json()["message"], "signature": "0xsigned"},
    )
    assert verification.json()["verified"] is True
    status = provider.get(f"/camino/api/v1/wallet-status?address={address}", headers=API_KEY)
    assert status.json()["kyc_verified"] is True
    minted = provider.post(
        "/camino/api/v1/mint-booking",
        headers=API_KEY,
        json={"wallet_address": address, "booking_ref": "booking-1"},
    )
    assert minted.json()["status"] == "submitted"
    assert minted.json()["tx_hash"].startswith("0x")


def test_external_crm_dynamic_callback_sink(clients):
    provider, management = clients
    response = provider.post(
        "/callbacks/external-crm/acme/onboarding/events",
        headers={"x-webhook-signature": "sha256=synthetic"},
        json={"event": "company.activated", "company_id": "company-1"},
    )
    assert response.status_code == 202
    assert response.json()["accepted"] is True
    state = management.get("/api/providers/external-crm/state").json()
    delivery = next(iter(state["deliveries"].values()))
    assert delivery["fixture_id"] == "acme"
    assert delivery["path"] == "onboarding/events"
    assert delivery["signature"] == "sha256=synthetic"
