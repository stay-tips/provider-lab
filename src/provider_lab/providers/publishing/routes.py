import base64
import hashlib
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(tags=["Publishing and storage providers"])

    async def payload(request: Request) -> dict[str, Any]:
        try:
            value = await request.json()
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    async def prepare(
        request: Request,
        provider: str,
        operation: str,
        *,
        auth_required: bool = True,
    ) -> tuple[TrafficCapture, Response | None, str | None, int]:
        capture = TrafficCapture()
        has_auth = bool(
            request.headers.get("authorization")
            or request.headers.get("x-api-key")
            or request.headers.get("pinata_api_key")
            or request.query_params.get("X-Amz-Signature")
        )
        if auth_required and not has_auth:
            early = await auth_error(
                runtime,
                request,
                capture,
                provider=provider,
                operation=operation,
            )
            return capture, early, None, 1
        early, rule_id, attempt = await apply_fault(
            runtime, request, capture, provider=provider, operation=operation
        )
        return capture, early, rule_id, attempt

    @router.get("/github/api/repos/{owner}/{repo}/commits")
    async def github_list_commits(owner: str, repo: str, request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "github", "list_commits")
        if early:
            return early
        async with runtime.state.lock:
            commits = [
                {"sha": item["sha"], "commit": item["commit"]}
                for item in runtime.state.resources["github"]["commits"].values()
            ]
        return await record_json(
            runtime,
            request,
            capture,
            provider="github",
            operation="list_commits",
            body=commits,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.get("/github/api/repos/{owner}/{repo}/commits/{sha}")
    async def github_get_commit(owner: str, repo: str, sha: str, request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "github", "get_commit")
        if early:
            return early
        async with runtime.state.lock:
            commit = runtime.state.resources["github"]["commits"].get(sha)
        return await record_json(
            runtime,
            request,
            capture,
            provider="github",
            operation="get_commit",
            body=commit or {"message": "Not Found"},
            status=200 if commit else 404,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/github/api/repos/{owner}/{repo}/dispatches")
    async def github_dispatch(owner: str, repo: str, request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(
            request, "github", "dispatch_repository_event"
        )
        if early:
            return early
        data = await payload(request)
        async with runtime.state.lock:
            dispatch_id = runtime.state.next_id("github-dispatch")
            runtime.state.resources["github"]["dispatches"][dispatch_id] = data
        await capture.record(
            runtime,
            request,
            provider="github",
            operation="dispatch_repository_event",
            response_status=204,
            response_body="",
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(status_code=204)

    @router.get("/github/api/search/code")
    async def github_search_code(request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(
            request, "github", "search_code", auth_required=False
        )
        if early:
            return early
        query = request.query_params.get("q", "")
        terms, _, requested_repo = query.partition(" repo:")
        needle = terms.strip().casefold()
        async with runtime.state.lock:
            raw_files = dict(runtime.state.resources["github"]["raw"])
        items = []
        for key, content in raw_files.items():
            owner, repo, _ref, path = key.split("/", 3)
            full_repo = f"{owner}/{repo}"
            if requested_repo and full_repo != requested_repo.strip():
                continue
            if needle and needle not in path.casefold() and needle not in content.casefold():
                continue
            items.append(
                {
                    "name": path.rsplit("/", 1)[-1],
                    "path": path,
                    "html_url": f"https://github.com/{full_repo}/blob/main/{path}",
                    "repository": {"full_name": full_repo},
                }
            )
        body = {"total_count": len(items), "incomplete_results": False, "items": items[:5]}
        return await record_json(
            runtime,
            request,
            capture,
            provider="github",
            operation="search_code",
            body=body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.get("/github/raw/{owner}/{repo}/{ref}/{path:path}")
    async def github_raw(owner: str, repo: str, ref: str, path: str, request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "github", "get_raw_content")
        if early:
            return early
        key = f"{owner}/{repo}/{ref}/{path}"
        async with runtime.state.lock:
            content = runtime.state.resources["github"]["raw"].get(key)
        status = 200 if content is not None else 404
        body = content if content is not None else "404: Not Found"
        await capture.record(
            runtime,
            request,
            provider="github",
            operation="get_raw_content",
            response_status=status,
            response_body=body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, status_code=status, media_type="text/plain")

    async def pin(request: Request, operation: str) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "pinata", operation)
        if early:
            return early
        raw = await request.body()
        digest = hashlib.sha256(raw).hexdigest()[:44]
        ipfs_hash = f"Qm{digest}"
        async with runtime.state.lock:
            runtime.state.resources["pinata"]["pins"][ipfs_hash] = {
                "operation": operation,
                "size": len(raw),
            }
        body = {
            "IpfsHash": ipfs_hash,
            "PinSize": len(raw),
            "Timestamp": runtime.state.clock.now().isoformat(),
        }
        return await record_json(
            runtime,
            request,
            capture,
            provider="pinata",
            operation=operation,
            body=body,
            request_body={"bytes": len(raw)},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/pinata/pinning/pinFileToIPFS")
    async def pinata_file(request: Request) -> Response:
        return await pin(request, "pin_file")

    @router.post("/pinata/pinning/pinJSONToIPFS")
    async def pinata_json(request: Request) -> Response:
        return await pin(request, "pin_json")

    @router.api_route("/b2/{bucket}/{key:path}", methods=["PUT", "GET", "DELETE"])
    async def b2_object(bucket: str, key: str, request: Request) -> Response:
        operation = {"PUT": "put_object", "GET": "get_object", "DELETE": "delete_object"}[
            request.method
        ]
        capture, early, rule_id, attempt = await prepare(request, "backblaze-b2", operation)
        if early:
            return early
        object_key = f"{bucket}/{key}"
        if request.method == "PUT":
            data = await request.body()
            async with runtime.state.lock:
                runtime.state.resources["backblaze-b2"]["objects"][object_key] = {
                    "body_base64": base64.b64encode(data).decode("ascii"),
                    "size": len(data),
                    "content_type": request.headers.get("content-type", "application/octet-stream"),
                }
            status, body, media_type = 200, b"", None
        elif request.method == "DELETE":
            async with runtime.state.lock:
                runtime.state.resources["backblaze-b2"]["objects"].pop(object_key, None)
            status, body, media_type = 204, b"", None
        else:
            async with runtime.state.lock:
                stored = runtime.state.resources["backblaze-b2"]["objects"].get(object_key)
            status = 200 if stored else 404
            body = base64.b64decode(stored["body_base64"]) if stored else b"NoSuchKey"
            media_type = stored["content_type"] if stored else "application/xml"
        await capture.record(
            runtime,
            request,
            provider="backblaze-b2",
            operation=operation,
            response_status=status,
            response_body={"bytes": len(body)},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, status_code=status, media_type=media_type)

    @router.get("/camino/health")
    async def camino_health(request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(
            request, "camino", "health_check", auth_required=False
        )
        if early:
            return early
        return await record_json(
            runtime,
            request,
            capture,
            provider="camino",
            operation="health_check",
            body={"status": "ok"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    mint_operations = {
        "mint-booking": "mint_booking",
        "mint-proof-of-stay": "mint_proof_of_stay",
        "mint-review": "mint_review",
        "mint-batch": "mint_batch",
        "mint-achievement": "mint_achievement",
    }

    @router.post("/camino/api/v1/{mint_path}")
    async def camino_mint(mint_path: str, request: Request) -> Response:
        operation = mint_operations.get(mint_path)
        if not operation:
            return Response(status_code=404)
        capture, early, rule_id, attempt = await prepare(request, "camino", operation)
        if early:
            return early
        data = await payload(request)
        async with runtime.state.lock:
            token_id = runtime.state.next_id("camino-token")
            result = {
                "status": "submitted",
                "token_id": token_id,
                "tx_hash": f"0x{hashlib.sha256(token_id.encode()).hexdigest()}",
            }
            runtime.state.resources["camino"]["mints"][token_id] = {**data, **result}
        return await record_json(
            runtime,
            request,
            capture,
            provider="camino",
            operation=operation,
            body=result,
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/camino/api/v1/watch-tx")
    async def camino_watch_tx(request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "camino", "watch_transaction")
        if early:
            return early
        data = await payload(request)
        async with runtime.state.lock:
            runtime.state.resources["camino"]["transactions"][data.get("tx_hash", "unknown")] = data
        return await record_json(
            runtime,
            request,
            capture,
            provider="camino",
            operation="watch_transaction",
            body={"status": "watching", "tx_hash": data.get("tx_hash")},
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.get("/camino/api/v1/wallet-auth/nonce")
    async def camino_nonce(request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "camino", "get_wallet_nonce")
        if early:
            return early
        address = request.query_params.get("address", "")
        nonce = runtime.state.next_id("nonce")
        message = (
            f"stay.tips wants you to sign in with your Camino account:\n{address}\n\nNonce: {nonce}"
        )
        async with runtime.state.lock:
            runtime.state.resources["camino"]["nonces"][address] = nonce
        return await record_json(
            runtime,
            request,
            capture,
            provider="camino",
            operation="get_wallet_nonce",
            body={"message": message, "nonce": nonce},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/camino/api/v1/wallet-auth/verify")
    async def camino_verify(request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(
            request, "camino", "verify_wallet_signature"
        )
        if early:
            return early
        data = await payload(request)
        address = data.get("address", "")
        verified = bool(address and data.get("message") and data.get("signature"))
        async with runtime.state.lock:
            runtime.state.resources["camino"]["wallets"][address] = {"verified": verified}
        return await record_json(
            runtime,
            request,
            capture,
            provider="camino",
            operation="verify_wallet_signature",
            body={"verified": verified, "address": address},
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.get("/camino/api/v1/wallet-status")
    async def camino_wallet_status(request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(request, "camino", "get_wallet_status")
        if early:
            return early
        address = request.query_params.get("address", "")
        async with runtime.state.lock:
            wallet = runtime.state.resources["camino"]["wallets"].get(address, {})
        body = {
            "wallet_address": address,
            "kyc_verified": wallet.get("verified", False),
            "pos_sbt_count": 1 if wallet.get("verified") else 0,
        }
        return await record_json(
            runtime,
            request,
            capture,
            provider="camino",
            operation="get_wallet_status",
            body=body,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/callbacks/external-crm/{fixture_id}/{path:path}")
    async def external_crm_callback(fixture_id: str, path: str, request: Request) -> Response:
        capture, early, rule_id, attempt = await prepare(
            request,
            "external-crm",
            "deliver_event",
            auth_required=False,
        )
        if early:
            return early
        data = await payload(request)
        async with runtime.state.lock:
            delivery_id = runtime.state.next_id("external-crm-delivery")
            delivery = {
                "id": delivery_id,
                "fixture_id": fixture_id,
                "path": path,
                "signature": request.headers.get("x-signature")
                or request.headers.get("x-webhook-signature"),
                "payload": data,
            }
            runtime.state.resources["external-crm"]["deliveries"][delivery_id] = delivery
        return await record_json(
            runtime,
            request,
            capture,
            provider="external-crm",
            operation="deliver_event",
            body={"accepted": True, "delivery_id": delivery_id},
            status=202,
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    return router
