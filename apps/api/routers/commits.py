"""提交与 PR 接口（第 15.5.2 章 / 第 16.2 章第八步）。

- `POST /v1/tasks/{id}/commit`：跑 G1 → G3 → G4 → G6，写事件与产物；
- `GET  /v1/tasks/{id}/commit`：只读 `commit.json` / `pr.json`，界面轮询不触发提交；
- `GET  /v1/tasks/{id}/pr`：直接返回 `PR.md` 文本，方便页面展示与复制。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from api.deps import get_artifacts, get_commit_workspace, get_state_store
from api.schemas import CommitRunResponse
from chain.commit import (
    PR_MARKDOWN,
    load_commit_result,
    load_pull_request,
    run_commit_chain,
)
from core.artifacts import LocalArtifactStore
from core.commit import CommitWorkspace
from core.errors import CommitNotFound
from core.statestore import StateStore

router = APIRouter(prefix="/v1/tasks", tags=["commit"])


@router.post(
    "/{task_id}/commit",
    response_model=CommitRunResponse,
    summary="运行分支/提交/PR 链路（G1/G3/G4/G6）",
)
async def run_commit(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
    workspace: Annotated[CommitWorkspace, Depends(get_commit_workspace)],
) -> CommitRunResponse:
    result = await run_commit_chain(
        task_id,
        store=store,
        artifacts=artifacts,
        workspace=workspace,
    )
    return CommitRunResponse(
        task_id=result.task_id,
        trace_id=result.trace_id,
        rev=result.rev,
        state=result.state,
        branch=result.branch,
        commit=result.commit,
        pr=result.pr,
        skipped=result.skipped,
    )


@router.get(
    "/{task_id}/commit",
    response_model=CommitRunResponse,
    summary="读取最近一次提交与 PR",
)
async def get_commit(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
) -> CommitRunResponse:
    view = await store.replay(task_id)
    commit = await load_commit_result(task_id, artifacts)
    if commit is None:
        raise CommitNotFound(f"任务 {task_id} 还没有提交记录，请先运行提交链路")
    pr = await load_pull_request(task_id, artifacts)
    return CommitRunResponse(
        task_id=task_id,
        trace_id=view.trace_id,
        rev=view.rev,
        state=view.state,
        branch=commit.branch,
        commit=commit,
        pr=pr,
        skipped=False,
    )


@router.get(
    "/{task_id}/pr",
    response_class=PlainTextResponse,
    summary="读取 PR.md 原文",
)
async def get_pr(
    task_id: UUID,
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
) -> str:
    try:
        return await artifacts.read_text(task_id, PR_MARKDOWN)
    except FileNotFoundError as exc:
        raise CommitNotFound(f"任务 {task_id} 还没有 PR.md，请先运行提交链路") from exc
