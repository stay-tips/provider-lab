def test_anthropic_message_and_tool_use(clients):
    provider, _ = clients
    response = provider.post(
        "/anthropic/v1/messages",
        headers={"x-api-key": "synthetic", "anthropic-version": "2023-06-01"},
        json={
            "model": "claude-sonnet-4-6",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": "Classify this place"}],
            "tools": [{"name": "classify_place", "input_schema": {"type": "object"}}],
        },
    )
    assert response.status_code == 200
    assert response.json()["content"][0]["type"] == "tool_use"
    assert response.json()["stop_reason"] == "tool_use"


def test_dashscope_openai_compatible_completion(clients):
    provider, _ = clients
    response = provider.post(
        "/dashscope/v1/chat/completions",
        headers={"authorization": "Bearer synthetic"},
        json={
            "model": "qwen-max",
            "messages": [{"role": "user", "content": "Summarize"}],
        },
    )
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"]
    assert response.json()["usage"]["total_tokens"] == 28


def test_deepl_translation_form_contract(clients):
    provider, management = clients
    response = provider.post(
        "/deepl/v2/translate",
        headers={
            "authorization": "DeepL-Auth-Key synthetic",
            "content-type": "application/x-www-form-urlencoded",
        },
        content="text=Benvenuto&target_lang=EN",
    )
    assert response.status_code == 200
    assert response.json()["translations"][0]["text"] == "[EN] Benvenuto"
    assert response.json()["translations"][0]["billed_characters"] == 9
    assert management.get("/api/providers/deepl").json()["counts"]["translations"] == 1
