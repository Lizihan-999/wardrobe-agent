from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class BizError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        retryable: bool = False,
        request_id: str | None = None,
        details: Any | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.request_id = request_id
        self.details = details


def _body(
    code: str,
    message: str,
    status_code: int,
    retryable: bool = False,
    request_id: str | None = None,
    details: Any | None = None,
) -> dict:
    err: dict = {"code": code, "message": message, "retryable": retryable}
    if request_id is not None:
        err["request_id"] = request_id
    if details is not None:
        err["details"] = details
    return {"error": err}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(BizError)
    async def _biz(request: Request, exc: BizError):
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(
                exc.code, exc.message, exc.status_code, exc.retryable, exc.request_id, exc.details
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content=_body("INVALID_INPUT", "请求参数校验失败", 422, details=[{"field": e["loc"], "type": e["type"]} for e in exc.errors()]),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content=_body("HTTP_ERROR", str(exc.detail), exc.status_code),
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        return JSONResponse(
            status_code=500,
            content=_body("INTERNAL_ERROR", "服务内部错误", 500, details=None),
        )
