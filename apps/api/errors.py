"""统一错误信封（第 15.5.1 章）。

领域异常在这里翻译成 HTTP 语义，业务层不认识状态码。
"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from core.errors import ProjectNotFound, RevisionConflict, TaskNotFound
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
