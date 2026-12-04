"""真实模型路径测试：OpenAI 兼容请求、JSON Schema 校验、重试与回退。"""

import json
from typing import Any

import httpx
import pytest

from core.codegen import GenerationResult, SymbolContract
from core.demo_project import DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED, DEMO_SKILL_PATH
from core.model_client import (
    FallbackModel,
    MockModel,
    ModelCallError,
    ModelNotConfigured,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailable,
    OpenAICompatibleModel,
    create_model_client,
    parse_json_object,
)
from core.patch import make_unified_diff
from shared.settings import Settings


def _valid_payload() -> dict[str, Any]:
    result = GenerationResult(
        summary="钳制冷却到非负",
        patch=make_unified_diff(DEMO_SKILL_PATH, DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED),
        symbol_contract=SymbolContract(
            symbol="Battle.Skill.CoolDown",
            kind="property",
            signature="public int CoolDown { get; private set; }",
            invariants=["value >= 0"],
        ),
        refs_used=["C1", "C2"],
        assumptions=["配置允许负值，读取侧兜底"],
    )
    return result.model_dump(mode="json")


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "model_mock": False,
        "model_gateway_url": "http://gateway.test/v1",
        "model_default": "test-model",
        "model_api_key": "test-key",
        "model_timeout_s": 5,
        "model_json_retries": 2,
        "model_json_mode": True,
        "model_fallback_mock": True,
    }
    values.update(overrides)
    return Settings(**values)


def _request() -> ModelRequest:
    return ModelRequest(
        node="N2",
        system="你是代码生成 Agent。",
        prompt="修复 Skill.CoolDown 负值",
        response_schema=GenerationResult.model_json_schema(),
    )


def _completion(
    content: str,
    *,
    prompt_tokens: int = 120,
    completion_tokens: int = 80,
    model: str = "test-model",
) -> dict[str, Any]:
    return {
        "model": model,
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    }


async def test_openai_model_sends_schema_and_parses_usage() -> None:
    calls: list[dict[str, Any]] = []
    headers: list[dict[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        headers.append(dict(request.headers))
        return httpx.Response(200, json=_completion(json.dumps(_valid_payload())))

    model = OpenAICompatibleModel(
        _settings(), transport=httpx.MockTransport(handler)
    )
    response = await model.complete(_request())

    assert response.structured is not None
    assert GenerationResult.model_validate(response.structured)
    assert response.tokens_in == 120
    assert response.tokens_out == 80
    assert response.attempts == 1
    assert response.latency_ms >= 0
    assert response.fallback is False

    body = calls[0]
    assert body["model"] == "test-model"
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"
    assert "JSON Schema" in body["messages"][0]["content"]
    assert "symbol_contract" in body["messages"][0]["content"]
    assert headers[0]["authorization"] == "Bearer test-key"


async def test_openai_model_repairs_schema_failure() -> None:
    calls: list[dict[str, Any]] = []
    replies = ['{"summary": "缺少 patch 等必填字段"}', json.dumps(_valid_payload())]

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=_completion(replies[len(calls) - 1]))

    model = OpenAICompatibleModel(
        _settings(), transport=httpx.MockTransport(handler)
    )
    response = await model.complete(_request())

    assert len(calls) == 2
    assert response.attempts == 2
    assert response.tokens_in == 240
    assert len(response.validation_errors) == 1
    assert "patch" in response.validation_errors[0]

    repair = calls[1]["messages"]
    assert len(repair) == 4
    assert repair[-2]["role"] == "assistant"
    assert "未通过校验" in repair[-1]["content"]


async def test_openai_model_gives_up_after_two_repairs() -> None:
    calls: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=_completion("这不是 JSON"))

    model = OpenAICompatibleModel(
        _settings(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ModelOutputInvalid) as info:
        await model.complete(_request())

    assert len(calls) == 3
    assert info.value.attempts == 3
    assert len(info.value.errors) == 3


async def test_openai_model_maps_network_error_to_unavailable() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    model = OpenAICompatibleModel(
        _settings(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ModelUnavailable, match="不可达"):
        await model.complete(_request())


async def test_openai_model_does_not_retry_auth_error() -> None:
    calls: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(401, text="invalid api key")

    model = OpenAICompatibleModel(
        _settings(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ModelCallError, match="401"):
        await model.complete(_request())

    assert len(calls) == 1


class _UnavailableModel:
    model_name = "dead-gateway"

    async def complete(self, request: ModelRequest) -> ModelResponse:
        raise ModelUnavailable("模型网关不可达：http://dead.test/v1")


async def test_fallback_model_uses_mock_when_unavailable() -> None:
    wrapper = FallbackModel(_UnavailableModel(), MockModel())
    response = await wrapper.complete(_request())

    assert response.fallback is True
    assert "不可达" in (response.fallback_reason or "")
    assert response.structured is not None
    assert GenerationResult.model_validate(response.structured)


async def test_create_model_client_switches() -> None:
    assert isinstance(create_model_client(_settings(model_mock=True)), MockModel)

    with pytest.raises(ModelNotConfigured, match="GDC_MODEL_GATEWAY_URL"):
        create_model_client(_settings(model_gateway_url=""))

    real = create_model_client(_settings(model_fallback_mock=False))
    assert isinstance(real, OpenAICompatibleModel)

    fallback = create_model_client(_settings(model_fallback_mock=True))
    assert isinstance(fallback, FallbackModel)


def test_parse_json_object_tolerates_fences_and_prose() -> None:
    fenced = '```json\n{"summary": "ok"}\n```'
    assert parse_json_object(fenced) == {"summary": "ok"}
    assert parse_json_object('说明文字\n{"summary": "ok"}\n结束') == {"summary": "ok"}

    with pytest.raises(ValueError, match="必须是 JSON 对象"):
        parse_json_object("[1, 2]")
