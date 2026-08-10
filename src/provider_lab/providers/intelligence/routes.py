from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import Response

from provider_lab.provider_gateway.helpers import apply_fault, auth_error, record_json
from provider_lab.provider_gateway.traffic import TrafficCapture
from provider_lab.runtime import Runtime


def create_router(runtime: Runtime) -> APIRouter:
    router = APIRouter(tags=["AI and translation providers"])

    async def payload(request: Request) -> dict[str, Any]:
        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                value = await request.json()
                return value if isinstance(value, dict) else {}
            except ValueError:
                return {}
        form = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
        return {key: values if len(values) > 1 else values[0] for key, values in form.items()}

    async def authorize_and_fault(
        request: Request, capture: TrafficCapture, provider: str, operation: str
    ) -> tuple[Response | None, str | None, int]:
        authorization = request.headers.get("authorization", "")
        has_auth = bool(authorization or request.headers.get("x-api-key"))
        if not has_auth:
            return (
                await auth_error(
                    runtime,
                    request,
                    capture,
                    provider=provider,
                    operation=operation,
                    body={"error": {"type": "authentication_error", "message": "API key required"}},
                ),
                None,
                1,
            )
        return await apply_fault(runtime, request, capture, provider=provider, operation=operation)

    @router.post("/anthropic/v1/messages")
    async def anthropic_create_message(request: Request) -> Response:
        capture = TrafficCapture()
        early, rule_id, attempt = await authorize_and_fault(
            request, capture, "anthropic", "create_message"
        )
        if early is not None:
            return early
        data = await payload(request)
        async with runtime.state.lock:
            message_id = runtime.state.next_id("msg")
            content: list[dict[str, Any]] = []
            tools = data.get("tools") or []
            if tools:
                tool = tools[0]
                content.append(
                    {
                        "type": "tool_use",
                        "id": runtime.state.next_id("toolu"),
                        "name": tool.get("name", "synthetic_tool"),
                        "input": {},
                    }
                )
                stop_reason = "tool_use"
            else:
                content.append({"type": "text", "text": "Synthetic Anthropic response."})
                stop_reason = "end_turn"
            response = {
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": data.get("model", "claude-sonnet-4-6"),
                "content": content,
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 24,
                    "output_tokens": 8,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
            }
            runtime.state.resources["anthropic"]["messages"][message_id] = {
                "request": data,
                "response": response,
            }
        return await record_json(
            runtime,
            request,
            capture,
            provider="anthropic",
            operation="create_message",
            body=response,
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/dashscope/v1/chat/completions")
    async def dashscope_completion(request: Request) -> Response:
        capture = TrafficCapture()
        early, rule_id, attempt = await authorize_and_fault(
            request, capture, "dashscope", "create_chat_completion"
        )
        if early is not None:
            return early
        data = await payload(request)
        async with runtime.state.lock:
            completion_id = runtime.state.next_id("chatcmpl")
            tools = data.get("tools") or []
            message: dict[str, Any] = {
                "role": "assistant",
                "content": None if tools else "Synthetic Qwen response.",
            }
            finish_reason = "stop"
            if tools:
                function = tools[0].get("function", {})
                message["tool_calls"] = [
                    {
                        "id": runtime.state.next_id("call"),
                        "type": "function",
                        "function": {
                            "name": function.get("name", "synthetic_tool"),
                            "arguments": "{}",
                        },
                    }
                ]
                finish_reason = "tool_calls"
            response = {
                "id": completion_id,
                "object": "chat.completion",
                "model": data.get("model", "qwen-max"),
                "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
            }
            runtime.state.resources["dashscope"]["completions"][completion_id] = {
                "request": data,
                "response": response,
            }
        return await record_json(
            runtime,
            request,
            capture,
            provider="dashscope",
            operation="create_chat_completion",
            body=response,
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    @router.post("/deepl/v2/translate")
    async def deepl_translate(request: Request) -> Response:
        capture = TrafficCapture()
        early, rule_id, attempt = await authorize_and_fault(
            request, capture, "deepl", "translate_text"
        )
        if early is not None:
            return early
        data = await payload(request)
        raw_text = data.get("text", "")
        texts = raw_text if isinstance(raw_text, list) else [raw_text]
        target = str(data.get("target_lang", "EN")).upper()
        async with runtime.state.lock:
            translation_id = runtime.state.next_id("deepl-translation")
            response = {
                "translations": [
                    {
                        "detected_source_language": str(data.get("source_lang", "IT")).upper(),
                        "text": f"[{target}] {text}",
                        "billed_characters": len(str(text)),
                        "model_type_used": "quality_optimized",
                    }
                    for text in texts
                ]
            }
            runtime.state.resources["deepl"]["translations"][translation_id] = {
                "request": data,
                "response": response,
            }
        return await record_json(
            runtime,
            request,
            capture,
            provider="deepl",
            operation="translate_text",
            body=response,
            request_body=data,
            fault_rule_id=rule_id,
            attempt_number=attempt,
        )

    return router
