"""本地 OpenAI 兼容网关 stub（仅用于离线联调，不参与演示主路径）。

第五步的完成标志要求"真实模型跑一次、关掉网络回退 Mock 仍能跑完"。
没有外网/API Key 时，用这个脚本验证**真实 HTTP 路径**：

    # 终端 A
    python scripts/dev_openai_stub.py            # 默认 127.0.0.1:8099
    # 终端 B
    $env:GDC_MODEL_MOCK="false"
    $env:GDC_MODEL_GATEWAY_URL="http://127.0.0.1:8099/v1"
    $env:GDC_MODEL_API_KEY="local-stub"
    gdc task run <task_id>

首次请求故意返回 schema 不合法的 JSON，第二次返回合法结果，
用来证明"JSON Schema 校验 + 自动修正"确实走了网络，而不是直接落 Mock。
设 `GDC_STUB_ALWAYS_VALID=1` 可关闭这个故障注入。
"""

import json
import os

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from core.model_client import MockModel, ModelRequest

app = FastAPI(title="GDC dev OpenAI stub", docs_url=None, redoc_url=None)

_state = {"calls": 0}
_always_valid = os.environ.get("GDC_STUB_ALWAYS_VALID") == "1"
_model_name = os.environ.get("GDC_STUB_MODEL", "stub-codegen-v1")


async def _valid_payload() -> dict[str, object]:
    response = await MockModel().complete(
        ModelRequest(node="N2", system="", prompt="")
    )
    assert response.structured is not None
    return response.structured

def _usage(payload: dict[str, object], content: str) -> dict[str, int]:
    return {
        "prompt_tokens": max(1, len(json.dumps(payload, ensure_ascii=False)) // 4),
        "completion_tokens": max(1, len(content) // 4),
    }


@app.get("/v1/models")
async def models() -> dict[str, object]:
    return {
        "object": "list",
        "data": [{"id": _model_name, "object": "model", "owned_by": "gdc-dev"}],
    }


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> JSONResponse:
    payload = await request.json()
    _state["calls"] += 1
    call_no = _state["calls"]

    if call_no == 1 and not _always_valid:
        content = json.dumps(
            {"summary": "第一次故意少字段，触发 JSON Schema 校验失败"},
            ensure_ascii=False,
        )
    else:
        content = json.dumps(await _valid_payload(), ensure_ascii=False)

    body = {
        "id": f"chatcmpl-stub-{call_no}",
        "object": "chat.completion",
        "model": _model_name,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": _usage(payload, content),
    }
    return JSONResponse(body)


if __name__ == "__main__":
    host = os.environ.get("GDC_STUB_HOST", "127.0.0.1")
    port = int(os.environ.get("GDC_STUB_PORT", "8099"))
    uvicorn.run(app, host=host, port=port, log_level="warning")
