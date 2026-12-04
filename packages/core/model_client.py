"""模型客户端抽象 + MockModel（第 16.2 章第四步 / ADR-87、ADR-89）。

上层只依赖 `ModelClient.complete()`；第五步把 Mock 换成 OpenAI 兼容实现时，
节点代码不改，只改这里的选择逻辑。Mock 不是临时脚手架，是演示兜底开关，
永远保留。
"""

from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from core.codegen import GenerationResult, SymbolContract
from core.demo_project import DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED, DEMO_SKILL_PATH
from core.patch import make_unified_diff
from shared.settings import Settings, get_settings


class ModelNotConfigured(Exception):
    """配置要求走真实模型，但真实模型还没接入（第五步）。"""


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


class ModelClient(Protocol):
    @property
    def model_name(self) -> str: ...

    async def complete(self, request: ModelRequest) -> ModelResponse: ...


def _estimate_tokens(text: str) -> int:
    # 粗略估算：中文按字符、英文按 4 字符折中，只用于卡片展示
    return max(1, len(text) // 3)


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
        )


def create_model_client(settings: Settings | None = None) -> ModelClient:
    """模型选择点：第四步只有 Mock，第五步在这里加 OpenAI 兼容实现。"""
    settings = settings or get_settings()
    if settings.model_mock:
        return MockModel()
    raise ModelNotConfigured(
        "真实模型尚未接入（第五步）；当前请设置 GDC_MODEL_MOCK=true 走 Mock 路径"
    )
