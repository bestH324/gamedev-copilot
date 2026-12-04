"""统一错误信封（第 15.5.1 章）。

领域异常在这里翻译成 HTTP 语义，业务层不认识状态码。
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from chain.executor import NodeExecutionError
from core.errors import (
    CommitBlockedError,
    CommitHookError,
    CommitInputError,
    CommitNotFound,
    GoldenSetError,
    MetricInputError,
    NodeActionError,
    NodeNotFound,
    PatchApplyError,
    ProjectNotFound,
    ReviewInputError,
    ReviewNotFound,
    RevisionConflict,
    TaskNotFound,
    WorkspacePathError,
)
from core.indexer import IndexUnavailable
from shared.enums import ErrorCode

logger = logging.getLogger(__name__)


def error_response(
    code: ErrorCode,
    message: str,
    status_code: int,
    *,
    details: dict[str, Any] | None = None,
    trace_id: str | None = None,
) -> JSONResponse:
    body = {
        "error": {
            "code": code.value,
            "message": message,
            "details": details or {},
            "trace_id": trace_id,
        }
    }
    return JSONResponse(status_code=status_code, content=body)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(TaskNotFound)
    async def _task_not_found(_: Request, exc: TaskNotFound) -> JSONResponse:
        return error_response(
            ErrorCode.NOT_FOUND,
            str(exc),
            status_code=404,
            details={"task_id": str(exc.task_id)},
        )

    @app.exception_handler(IndexUnavailable)
    async def _index_unavailable(_: Request, exc: IndexUnavailable) -> JSONResponse:
        # 目标仓库没起/没种子：这不是 500，客户端应看到可操作的 409
        return error_response(
            ErrorCode.INDEX_STALE,
            str(exc),
            status_code=409,
        )

    @app.exception_handler(ProjectNotFound)
    async def _project_not_found(_: Request, exc: ProjectNotFound) -> JSONResponse:
        return error_response(
            ErrorCode.NOT_FOUND,
            str(exc),
            status_code=404,
            details={"project_id": str(exc.project_id)},
        )

    @app.exception_handler(RevisionConflict)
    async def _revision_conflict(_: Request, exc: RevisionConflict) -> JSONResponse:
        return error_response(
            ErrorCode.STATE_CONFLICT,
            str(exc),
            status_code=409,
            details={"expected_rev": exc.expected, "current_rev": exc.current},
            trace_id=exc.trace_id,
        )

    @app.exception_handler(ReviewInputError)
    async def _review_input_error(_: Request, exc: ReviewInputError) -> JSONResponse:
        # 还没跑 N6 / 补丁丢失：不是 500，客户端应先完成上一步
        return error_response(ErrorCode.STATE_CONFLICT, str(exc), status_code=409)

    @app.exception_handler(ReviewNotFound)
    async def _review_not_found(_: Request, exc: ReviewNotFound) -> JSONResponse:
        return error_response(ErrorCode.NOT_FOUND, str(exc), status_code=404)

    @app.exception_handler(CommitInputError)
    async def _commit_input_error(_: Request, exc: CommitInputError) -> JSONResponse:
        # 缺补丁 / 缺评审 / 补丁已变化：客户端应先完成上一步，不是 500
        return error_response(ErrorCode.STATE_CONFLICT, str(exc), status_code=409)

    @app.exception_handler(CommitBlockedError)
    async def _commit_blocked(_: Request, exc: CommitBlockedError) -> JSONResponse:
        return error_response(
            ErrorCode.STATE_CONFLICT,
            str(exc),
            status_code=409,
            details={"blocking": exc.blocking},
        )

    @app.exception_handler(CommitNotFound)
    async def _commit_not_found(_: Request, exc: CommitNotFound) -> JSONResponse:
        return error_response(ErrorCode.NOT_FOUND, str(exc), status_code=404)

    @app.exception_handler(CommitHookError)
    async def _commit_hook_error(_: Request, exc: CommitHookError) -> JSONResponse:
        return error_response(
            ErrorCode.VALIDATION_ERROR,
            str(exc),
            status_code=422,
            details={"failed_hooks": exc.failed},
        )

    @app.exception_handler(NodeNotFound)
    async def _node_not_found(_: Request, exc: NodeNotFound) -> JSONResponse:
        return error_response(
            ErrorCode.NOT_FOUND,
            str(exc),
            status_code=404,
            details={"node": exc.node},
        )

    @app.exception_handler(NodeActionError)
    async def _node_action_error(_: Request, exc: NodeActionError) -> JSONResponse:
        # 重试/跳过被状态机拒绝：不是 500，客户端应刷新后换一个动作
        return error_response(ErrorCode.STATE_CONFLICT, str(exc), status_code=409)

    @app.exception_handler(PatchApplyError)
    async def _patch_apply_error(_: Request, exc: PatchApplyError) -> JSONResponse:
        return error_response(ErrorCode.STATE_CONFLICT, str(exc), status_code=409)

    @app.exception_handler(MetricInputError)
    async def _metric_input_error(_: Request, exc: MetricInputError) -> JSONResponse:
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), status_code=422)

    @app.exception_handler(GoldenSetError)
    async def _golden_set_error(_: Request, exc: GoldenSetError) -> JSONResponse:
        # Golden Set 是随代码发布的资产；缺失/损坏说明部署不完整，不是客户端参数问题
        return error_response(ErrorCode.INTERNAL, str(exc), status_code=500)

    @app.exception_handler(WorkspacePathError)
    async def _workspace_path_error(_: Request, exc: WorkspacePathError) -> JSONResponse:
        # 越界 / 不存在 / 二进制：预览请求本身有问题，不是服务端故障
        return error_response(ErrorCode.NOT_FOUND, str(exc), status_code=404)

    @app.exception_handler(NodeExecutionError)
    async def _node_execution_error(_: Request, exc: NodeExecutionError) -> JSONResponse:
        # 钩子失败在节点层被包成 NodeExecutionError；把可操作的原因还原出来
        if isinstance(exc.cause, CommitHookError):
            return error_response(
                ErrorCode.VALIDATION_ERROR,
                str(exc.cause),
                status_code=422,
                details={"node": exc.node_id, "failed_hooks": exc.cause.failed},
            )
        return error_response(
            ErrorCode.INTERNAL,
            str(exc),
            status_code=500,
            details={"node": exc.node_id, "attempts": exc.attempts},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(
            ErrorCode.VALIDATION_ERROR,
            "请求参数不合法",
            status_code=422,
            details={"errors": jsonable_encoder(exc.errors())},
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return error_response(ErrorCode.INTERNAL, "服务内部错误", status_code=500)
