import base64
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.models import CallbackRecord
from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime

SIGNED_PDF = b"%PDF-1.4\n% Provider Lab synthetic signed document\n%%EOF\n"


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(prefix="/esignature", tags=["OpenAPI e-signature"])

    async def authorize(
        request: Request, operation: str, capture: TrafficCapture
    ) -> Response | None:
        if request.headers.get("authorization", "").startswith("Bearer "):
            return None
        return await auth_error(
            runtime,
            request,
            capture,
            provider="openapi-esignature",
            operation=operation,
            body={"error": "unauthorized", "message": "Bearer token required"},
        )

    @router.post("/EU-SES")
    async def create_session(request: Request) -> Response:
        capture = TrafficCapture()
        unauthorized = await authorize(request, "create_session", capture)
        if unauthorized is not None:
            return unauthorized
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="openapi-esignature",
            operation="create_session",
        )
        if early is not None:
            return early
        payload = await request.json()
        encoded_document = payload.get("inputDocuments", "")
        try:
            document = base64.b64decode(encoded_document, validate=True)
        except ValueError, TypeError:
            document = b""
        if not document or not payload.get("signers"):
            body = {"error": "invalid_request", "message": "inputDocuments and signers required"}
            return await record_json(
                runtime,
                request,
                capture,
                provider="openapi-esignature",
                operation="create_session",
                body=body,
                status=422,
                request_body=payload,
                fault_rule_id=rule_id,
                attempt_number=attempt,
            )
        async with runtime.state.lock:
            session_id = runtime.state.next_id("esignature-session")
            signers = [
                {
                    **signer,
                    "status": "WAITING",
                    "url": (
                        f"{str(request.base_url).rstrip('/')}/esignature/sign/"
                        f"{session_id}/{index + 1}"
                    ),
                }
                for index, signer in enumerate(payload["signers"])
            ]
            session: dict[str, Any] = {
                "id": session_id,
                "title": payload.get("title", ""),
                "description": payload.get("description", ""),
                "status": "PENDING",
                "signers": signers,
                "poll_count": 0,
                "signedDocumentUrl": (
                    f"{str(request.base_url).rstrip('/')}/esignature/documents/{session_id}/signed"
                ),
                "createdAt": runtime.state.clock.now().isoformat(),
            }
            runtime.state.resources["openapi-esignature"]["sessions"][session_id] = session
            runtime.state.resources["openapi-esignature"]["documents"][session_id] = {
                "id": session_id,
                "size": len(document),
                "status": "pending",
            }
            callback = payload.get("callback") or {}
            if callback.get("url"):
                callback_id = runtime.state.next_id("callback")
                runtime.state.callbacks[callback_id] = CallbackRecord(
                    id=callback_id,
                    provider="openapi-esignature",
                    target_url=callback["url"],
                    payload={"event": "DONE", "id": session_id, "status": "DONE"},
                )
        body = {"data": {key: value for key, value in session.items() if key != "poll_count"}}
        return await record_json(
            runtime,
            request,
            capture,
            provider="openapi-esignature",
            operation="create_session",
            body=body,
            status=201,
            request_body={**payload, "inputDocuments": "<base64 document>"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.get("/signatures/{session_id}/detail")
    async def get_session_status(session_id: str, request: Request) -> Response:
        capture = TrafficCapture()
        unauthorized = await authorize(request, "get_session_status", capture)
        if unauthorized is not None:
            return unauthorized
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="openapi-esignature",
            operation="get_session_status",
        )
        if early is not None:
            return early
        async with runtime.state.lock:
            session = runtime.state.resources["openapi-esignature"]["sessions"].get(session_id)
            if session is not None:
                session["poll_count"] += 1
                session["status"] = "DONE"
                session["completedAt"] = runtime.state.clock.advance(milliseconds=1000).isoformat()
                session["signers"] = [
                    {**signer, "status": "SIGNED"} for signer in session["signers"]
                ]
                runtime.state.resources["openapi-esignature"]["documents"][session_id]["status"] = (
                    "signed"
                )
        if session is None:
            body: Any = {"error": "not_found", "message": "Signature session not found"}
            status = 404
        else:
            body = {key: value for key, value in session.items() if key != "poll_count"}
            status = 200
        return await record_json(
            runtime,
            request,
            capture,
            provider="openapi-esignature",
            operation="get_session_status",
            body=body,
            status=status,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.get("/documents/{session_id}/signed")
    async def download_signed_document(session_id: str, request: Request) -> Response:
        capture = TrafficCapture()
        unauthorized = await authorize(request, "download_signed_document", capture)
        if unauthorized is not None:
            return unauthorized
        early, rule_id, attempt = await apply_fault(
            runtime,
            request,
            capture,
            provider="openapi-esignature",
            operation="download_signed_document",
        )
        if early is not None:
            return early
        async with runtime.state.lock:
            document = runtime.state.resources["openapi-esignature"]["documents"].get(session_id)
        status = 200 if document and document["status"] == "signed" else 404
        body = SIGNED_PDF if status == 200 else b""
        await capture.record(
            runtime,
            request,
            provider="openapi-esignature",
            operation="download_signed_document",
            response_status=status,
            response_body=f"<PDF {len(body)} bytes>" if body else {"error": "not_found"},
            response_headers={"content-type": "application/pdf"},
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )
        return Response(body, status_code=status, media_type="application/pdf")

    @router.get("/sign/{session_id}/{signer_number}")
    async def signing_page(session_id: str, signer_number: int) -> Response:
        return Response(
            f"Provider Lab signing page for {session_id}, signer {signer_number}",
            media_type="text/plain",
        )

    return router
