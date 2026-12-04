"""ModelClient 抽象测试：Mock 返回结构化补丁且补丁可应用。"""

from core.codegen import GenerationResult
from core.demo_project import DEMO_FILES
from core.model_client import MockModel, ModelRequest
from core.patch import check_patch_applies


async def test_mock_returns_structured_generation_result() -> None:
    response = await MockModel().complete(
        ModelRequest(node="N2", system="system", prompt="requirement")
    )

    assert response.model_name == "gdc-mock-codegen-v1"
    assert response.structured is not None
    assert response.tokens_in > 0
    assert response.tokens_out > 0

    result = GenerationResult.model_validate(response.structured)
    assert result.symbol_contract.symbol == "Battle.Skill.CoolDown"
    assert result.assumptions
    stats = check_patch_applies(result.patch, DEMO_FILES)
    assert stats.paths == ("Assets/Scripts/Battle/Skill.cs",)
