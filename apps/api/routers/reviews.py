"""评审接口（第 15.5.2 章）：`POST/GET /v1/tasks/{id}/review`。

POST 跑 R1/R2/R6 + G2，写 `NodeCompleted:R1/R2/R6/G2` 与四个产物；
GET 只读最近一次产物，界面轮询不会重复触发评审。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.deps import get_artifacts, get_state_store
from api.schemas import ReviewRunResponse
from chain.review import load_review_result, run_review_chain
from core.artifacts import LocalArtifactStore
from core.errors import ReviewNotFound
from core.statestore import StateStore
from shared.settings import get_settings

router = APIRouter(prefix="/v1/tasks", tags=["review"])


@router.post(
    "/{task_id}/review",
    response_model=ReviewRunResponse,
    summary="运行评审与门禁",
)
async def run_review(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
) -> ReviewRunResponse:
    result = await run_review_chain(
        task_id,
        store=store,
        artifacts=artifacts,
        warning_threshold=get_settings().review_warning_threshold,
    )
    return ReviewRunResponse(
        task_id=result.task_id,
        trace_id=result.trace_id,
        rev=result.rev,
        report=result.report,
        gate=result.gate,
        skipped=result.skipped,
    )


@router.get(
    "/{task_id}/review",
    response_model=ReviewRunResponse,
    summary="读取最近一次评审报告与门禁结论",
)
async def get_review(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
) -> ReviewRunResponse:
    view = await store.replay(task_id)
    report, gate = await load_review_result(task_id, artifacts)
    if report is None:
        raise ReviewNotFound(f"任务 {task_id} 还没有评审报告，请先运行评审")
    return ReviewRunResponse(
        task_id=task_id,
        trace_id=view.trace_id,
        rev=view.rev,
        report=report,
        gate=gate,
        skipped=False,
    )
