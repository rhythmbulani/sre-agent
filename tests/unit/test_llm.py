import json

import httpx
import pytest

from agent.llm import LLMOutputError, LLMUnavailable, Message, OllamaProvider
from agent.schemas import GatherStep


def provider(handler):
    return OllamaProvider(
        "http://ollama:11434",
        "llama3.1:8b",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_request_is_deterministic_and_schema_constrained():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "message": {"content": json.dumps({"thought": "t", "decision": "done"})},
                "prompt_eval_count": 812,
                "eval_count": 25,
            },
        )

    result = provider(handler).complete([Message("user", "hi")], GatherStep)
    assert seen["model"] == "llama3.1:8b" and seen["stream"] is False
    assert seen["options"]["temperature"] == 0 and seen["options"]["num_ctx"] == 8192
    assert seen["format"] == GatherStep.model_json_schema()
    assert result.parsed.decision == "done"
    assert (result.prompt_tokens, result.completion_tokens) == (812, 25)


def test_invalid_output_raises_with_raw_text_and_token_counts():
    def handler(req):
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"decision": "maybe"}'},
                "prompt_eval_count": 10,
                "eval_count": 3,
            },
        )

    with pytest.raises(LLMOutputError) as err:
        provider(handler).complete([Message("user", "hi")], GatherStep)
    assert err.value.raw == '{"decision": "maybe"}' and err.value.prompt_tokens == 10
    assert "decision" in str(err.value)


def test_unreachable_server_is_reported_as_unavailable():
    def handler(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMUnavailable):
        provider(handler).complete([Message("user", "hi")], GatherStep)
