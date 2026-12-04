"""模型客户端抽象 + Mock + OpenAI 兼容实现（第 16.2 章第四、五步）。

上层只依赖 `ModelClient.complete()`；第五步接入真实网关后节点代码不变。
Mock 不是临时脚手架，是演示兜底开关，永远保留：

- `GDC_MODEL_MOCK=true`：完全离线，固定返回可应用的补丁；
- `GDC_MODEL_MOCK=false`：走 OpenAI 兼容网关；输出按 JSON Schema 校验，
  不合格自动重试（默认 2 次）；网关不可达时默认回退 Mock 跑完整条链路。

真实模型与 Mock 的差别只体现在 `ModelResponse` 的元数据里：
`model_name` / `tokens_in` / `tokens_out` / `latency_ms` / `attempts` / `fallback`。
"""

import json
import logging
from dataclasses import dataclass
from time import perf_counter
from typing import Any, Protocol

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import BaseModel, ConfigDict, Field

from core.codegen import GenerationResult, SymbolContract
from core.demo_project import DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED, DEMO_SKILL_PATH
from core.patch import make_unified_diff
from shared.settings import Settings, get_settings

logger = logging.getLogger(__name__)

_MAX_OUTPUT_CHARS = 8000
_MAX_ERROR_CHARS = 500


class ModelNotConfigured(Exception):
    """要求走真实模型，但网关/密钥等配置不完整。"""


class ModelUnavailable(Exception):
    """网关不可达、超时、限流或 5xx；可回退 Mock，也可由执行器重试。"""


class ModelCallError(Exception):
    """请求本身有问题（4xx、响应不是 Chat Completions 结构）；重试无意义。"""


class ModelOutputInvalid(Exception):
    """连续多次输出都不符合 JSON Schema，重试已用尽。"""

    def __init__(self, message: str, *, attempts: int, errors: list[str]) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.errors = errors


class ModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str
    system: str
    prompt: str
    response_schema: dict[str, Any] | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=8192, ge=1)


class ModelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    structured: dict[str, Any] | None = None
    model_name: str
    tokens_in: int = 0
    tokens_out: int = 0
    finish_reason: str = "stop"
    # 第五步新增：耗时与输出重试次数，供事件指标使用
    latency_ms: int = 0
    attempts: int = 1
    validation_errors: list[str] = Field(default_factory=list)
    fallback: bool = False
    fallback_reason: str | None = None


class ModelClient(Protocol):
    @property
    def model_name(self) -> str: ...

    async def complete(self, request: ModelRequest) -> ModelResponse: ...


def _estimate_tokens(text: str) -> int:
    # 粗略估算：中文按字符、英文按 4 字符折中，只在网关没给 usage 时兜底
    return max(1, len(text) // 3)


def parse_json_object(text: str) -> dict[str, Any]:
    """从模型输出中取出 JSON 对象，容忍 Markdown 围栏与前后说明文字。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines)

    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as first_error:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError(
                f"输出不是合法 JSON：{first_error.msg}"
                f"（第 {first_error.lineno} 行第 {first_error.colno} 列）"
            ) from first_error
        try:
            value = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"输出不是合法 JSON：{exc.msg}（第 {exc.lineno} 行第 {exc.colno} 列）"
            ) from exc

    if not isinstance(value, dict):
        raise ValueError("模型输出必须是 JSON 对象")
    return value


class MockModel:
    """固定返回一份可应用的结构化补丁；用于离线演示与测试兜底。"""

    def __init__(self) -> None:
        self._model_name = "gdc-mock-codegen-v1"

    @property
    def model_name(self) -> str:
        return self._model_name

    async def complete(self, request: ModelRequest) -> ModelResponse:
        result = GenerationResult(
            summary="将 Skill.CoolDown 钳制到非负，避免负冷却导致剩余时间为负",
            patch=make_unified_diff(
                DEMO_SKILL_PATH, DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED
            ),
            symbol_contract=SymbolContract(
                symbol="Battle.Skill.CoolDown",
                kind="property",
                signature="public int CoolDown { get; private set; }",
                visibility="public",
                depends_on=["Battle.SkillConfig.coolDown"],
                invariants=["value >= 0"],
                callers=["Battle.Skill.UpdateCooldown", "Battle.Skill.RemainingSeconds"],
                changed=False,
            ),
            refs_used=["C1", "C2", "C3", "C4"],
            assumptions=[
                "配置表允许 coolDown 为负值，已在钳制层兜底（来源：doc://design/combat_v3#cooldown）"
            ],
        )
        text = result.model_dump_json(indent=2)
        return ModelResponse(
            text=text,
            structured=result.model_dump(mode="json"),
            model_name=self._model_name,
            tokens_in=_estimate_tokens(request.system + request.prompt),
            tokens_out=_estimate_tokens(text),
            latency_ms=0,
            attempts=1,
        )


@dataclass(frozen=True)
class _RawCompletion:
    text: str
    model_name: str
    tokens_in: int
    tokens_out: int
    finish_reason: str


class OpenAICompatibleModel:
    """OpenAI Chat Completions 兼容客户端。

    只依赖 `POST {gateway}/chat/completions`，不绑定具体厂商。
    输出不合格（不是 JSON / 不符合 Schema）时把错误回灌给模型再试，
    最多 1 次首答 + `model_json_retries` 次修正。
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        gateway = settings.model_gateway_url.strip()
        if not gateway:
            raise ModelNotConfigured(
                "GDC_MODEL_MOCK=false 但未配置 GDC_MODEL_GATEWAY_URL；"
                "请填写 OpenAI 兼容网关（到 /v1 为止）或改回 GDC_MODEL_MOCK=true"
            )
        self._url = _chat_completions_url(gateway)
        self._model = settings.model_default
        self._api_key = settings.model_api_key
        self._timeout = settings.model_timeout_s
        self._json_mode = settings.model_json_mode
        self._max_attempts = max(1, settings.model_json_retries + 1)
        self._transport = transport

    @property
    def model_name(self) -> str:
        return self._model

    async def complete(self, request: ModelRequest) -> ModelResponse:
        validator = _build_validator(request.response_schema)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _system_prompt(request)},
            {"role": "user", "content": request.prompt},
        ]
        errors: list[str] = []
        tokens_in = 0
        tokens_out = 0
        started = perf_counter()

        async with httpx.AsyncClient(
            timeout=self._timeout, transport=self._transport
        ) as client:
            for attempt in range(1, self._max_attempts + 1):
                raw = await self._post(client, messages, request)
                tokens_in += raw.tokens_in
                tokens_out += raw.tokens_out
                try:
                    structured = parse_json_object(raw.text)
                    if validator is not None:
                        validator.validate(structured)
                except (ValueError, ValidationError) as exc:
                    message = _format_output_error(exc)
                    errors.append(message)
                    logger.warning(
                        "model output rejected (attempt %d/%d): %s",
                        attempt,
                        self._max_attempts,
                        message,
                    )
                    if attempt >= self._max_attempts:
                        raise ModelOutputInvalid(
                            f"模型输出连续 {attempt} 次未通过 JSON Schema 校验：{message}",
                            attempts=attempt,
                            errors=errors,
                        ) from exc
                    messages.extend(
                        [
                            {"role": "assistant", "content": raw.text[:_MAX_OUTPUT_CHARS]},
                            {"role": "user", "content": _repair_prompt(message)},
                        ]
                    )
                    continue

                return ModelResponse(
                    text=raw.text,
                    structured=structured,
                    model_name=raw.model_name,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    finish_reason=raw.finish_reason,
                    latency_ms=int((perf_counter() - started) * 1000),
                    attempts=attempt,
                    validation_errors=errors,
                )

        # 逻辑上不可达：循环最后一次必 return 或 raise
        raise AssertionError("模型输出校验循环异常结束")

    async def _post(
        self,
        client: httpx.AsyncClient,
        messages: list[dict[str, Any]],
        request: ModelRequest,
    ) -> _RawCompletion:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.response_schema is not None and self._json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            response = await client.post(self._url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ModelUnavailable(
                f"模型网关超时（{self._timeout}s）：{self._url}"
            ) from exc
        except httpx.HTTPError as exc:
            raise ModelUnavailable(
                f"模型网关不可达：{self._url}（{type(exc).__name__}）"
            ) from exc

        if response.status_code == 429:
            raise ModelUnavailable(f"模型网关限流（429）：{_body_snippet(response)}")
        if response.status_code >= 500:
            raise ModelUnavailable(
                f"模型网关返回 {response.status_code}：{_body_snippet(response)}"
            )
        if response.status_code >= 400:
            raise ModelCallError(
                f"模型网关拒绝请求（{response.status_code}）：{_body_snippet(response)}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ModelCallError("模型网关返回的不是 JSON") from exc
        if not isinstance(data, dict):
            raise ModelCallError("模型网关响应不是 JSON 对象")

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ModelCallError("模型网关响应缺少 choices")
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message")
        content = message.get("content") if isinstance(message, dict) else ""
        text = _content_text(content)

        usage_raw = data.get("usage")
        usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
        tokens_in = _usage_int(usage, "prompt_tokens", "input_tokens")
        tokens_out = _usage_int(usage, "completion_tokens", "output_tokens")
        if tokens_in <= 0:
            tokens_in = _estimate_tokens(
                "\n".join(str(item.get("content", "")) for item in messages)
            )
        if tokens_out <= 0:
            tokens_out = _estimate_tokens(text)

        model_name = data.get("model")
        return _RawCompletion(
            text=text,
            model_name=model_name if isinstance(model_name, str) and model_name else self._model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            finish_reason=str(first.get("finish_reason") or "stop"),
        )


class FallbackModel:
    """真实模型不可用时回退 Mock；只兜网络/限流/5xx，不掩盖输出质量问题。"""

    def __init__(self, primary: ModelClient, fallback: ModelClient) -> None:
        self._primary = primary
        self._fallback = fallback

    @property
    def model_name(self) -> str:
        return self._primary.model_name

    async def complete(self, request: ModelRequest) -> ModelResponse:
        started = perf_counter()
        try:
            return await self._primary.complete(request)
        except ModelUnavailable as exc:
            reason = str(exc)
            logger.warning("model unavailable, falling back to mock: %s", reason)
            response = await self._fallback.complete(request)
            return response.model_copy(
                update={
                    "fallback": True,
                    "fallback_reason": reason[:_MAX_ERROR_CHARS],
                    # 记录真实尝试 + 回退的总耗时，避免事件里显示 0ms
                    "latency_ms": int((perf_counter() - started) * 1000),
                }
            )


def create_model_client(settings: Settings | None = None) -> ModelClient:
    """模型选择点：Mock / 真实网关（可选自动回退 Mock）。"""
    settings = settings or get_settings()
    if settings.model_mock:
        return MockModel()

    primary = OpenAICompatibleModel(settings)
    if settings.model_fallback_mock:
        return FallbackModel(primary, MockModel())
    return primary


def _chat_completions_url(gateway: str) -> str:
    cleaned = gateway.rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _build_validator(
    schema: dict[str, Any] | None,
) -> Draft202012Validator | None:
    if schema is None:
        return None
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ModelCallError(f"response_schema 不是合法 JSON Schema：{exc.message}") from exc
    return Draft202012Validator(schema)


def _system_prompt(request: ModelRequest) -> str:
    parts = [request.system.strip()]
    if request.response_schema is not None:
        schema_text = json.dumps(request.response_schema, ensure_ascii=False)
        parts.append(
            "输出必须符合以下 JSON Schema，只返回一个 JSON 对象：\n"
            "不要 Markdown 围栏，不要额外解释。\n"
            f"{schema_text}"
        )
    return "\n\n".join(part for part in parts if part)


def _repair_prompt(error: str) -> str:
    return (
        f"上一次输出未通过校验：{error}\n"
        "请修正后只返回一个 JSON 对象；不要 Markdown 围栏，不要解释。"
    )


def _format_output_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        path = ".".join(str(item) for item in exc.absolute_path) or "$"
        return f"{path}: {exc.message}"
    return str(exc)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") not in (None, "text"):
                continue
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)
    return ""


def _usage_int(usage: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = usage.get(key)
        if isinstance(value, int) and value > 0:
            return value
    return 0


def _body_snippet(response: httpx.Response) -> str:
    return response.text.strip()[:_MAX_ERROR_CHARS] or "<empty body>"
