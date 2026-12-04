"""检索接口（第 15.5.2 / 15.5.3 章）：`POST /v1/retrieve`。

演示口径：
- 入参按第 10.5 章的 `RetrievalRequest` 简化，只有 `task_id` 必填；
- 任务 → 项目 → 目标仓库，检索前按文件 sha 判断索引是否过期；
- 返回 `frag_id` / `score` / `sources`，并附带 P0–P3 预算裁剪结果与路由计数。

N1 内部装配走同一个 `Retriever`，所以接口看到的召回与节点实际用的是同一份。
"""

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import get_retriever, get_state_store
from api.schemas import (
    DroppedFragment,
    RetrievalFragment,
    RetrievalFragmentPayload,
    RetrieveRequest,
    RetrieveResponse,
)
from core.codegen import ContextFragment
from core.retrieval import Retriever, fit_budget
from core.statestore import StateStore

router = APIRouter(prefix="/v1", tags=["retrieval"])


@router.post("/retrieve", response_model=RetrieveResponse, summary="统一检索入口")
async def retrieve(
    payload: RetrieveRequest,
    store: Annotated[StateStore, Depends(get_state_store)],
    retriever: Annotated[Retriever, Depends(get_retriever)],
) -> RetrieveResponse:
    view = await store.replay(payload.task_id)
    result = await retriever.retrieve(
        project_id=view.project_id,
        requirement=view.requirement,
        task_id=view.task_id,
        node=payload.node,
        query=payload.overrides.query,
        top_k=payload.overrides.top_k,
    )

    budget_tokens = payload.budget.tokens or retriever.budget_tokens
    fitted = fit_budget(result.fragments, budget_tokens)

    fragments = [
        _to_fragment(fragment, consume_kind=payload.consume_kind) for fragment in fitted.fragments
    ]
    dropped = [
        DroppedFragment(
            frag_id=str(item.get("frag_id", "")),
            reason=str(item.get("reason", "unknown")),
            priority=item.get("priority"),
            symbol=item.get("symbol"),
            score=item.get("score"),
            tokens_est=item.get("tokens_est"),
        )
        for item in [*result.dropped, *fitted.dropped]
    ]

    stats = {
        **result.stats,
        "budget_tokens": budget_tokens,
        "used_tokens": fitted.used_tokens,
        "degraded_actions": len(fitted.degraded),
    }
    return RetrieveResponse(
        req_id=payload.req_id or result.req_id,
        frag_set_id=result.frag_set_id,
        index_ver=result.index_ver,
        fragments=fragments,
        dropped=dropped,
        stats=stats,
        degraded=result.degraded or fitted.truncated,
        degraded_reason=result.degraded_reason
        or ("budget_trimmed" if fitted.truncated else None),
        elapsed_ms=result.elapsed_ms,
    )


def _to_fragment(fragment: ContextFragment, *, consume_kind: str) -> RetrievalFragment:
    return RetrievalFragment(
        frag_id=fragment.frag_id,
        consume_kind="requirement" if fragment.kind == "requirement" else consume_kind,
        payload=RetrievalFragmentPayload(
            content=fragment.content,
            path=fragment.path,
            symbol=fragment.symbol,
            start_line=fragment.start_line,
            end_line=fragment.end_line,
            priority=fragment.priority,
            tokens_est=fragment.tokens_est,
            trimmed=fragment.trimmed,
        ),
        sources=list(fragment.sources),
        score=fragment.score,
        scope="task" if fragment.kind == "requirement" else "project",
        trust="code",
    )
