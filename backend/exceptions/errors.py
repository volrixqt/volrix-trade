from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from brokers import BrokerError
from brokers.shared.base import failure

from ..schemas.envelope import error_body, http_kind
from ..services.access.crypto import VaultError

FIELDS_MESSAGE = "Check the highlighted fields."


class FieldErrors(Exception):
    def __init__(self, fields: dict[str, str]):
        super().__init__(fields)
        self.fields = fields


class Conflict(Exception):
    def __init__(self, message: str, **data):
        super().__init__(message)
        self.message = message
        self.data = data


def _fields_response(fields: dict[str, str]) -> JSONResponse:
    error = {**failure("invalid_request"), "fields": fields}
    return JSONResponse(status_code=422, content=error_body(FIELDS_MESSAGE, error, fields=fields))


def broker_error_response(exc: BrokerError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content=error_body(exc.message, exc.to_error()))


def install(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        fields: dict[str, str] = {}
        for error in exc.errors():
            name = ".".join(str(part) for part in error["loc"] if part not in ("body", "query", "path"))
            context_error = error.get("ctx", {}).get("error")
            message = str(context_error) if error["type"] == "value_error" and context_error else error["msg"]
            if error["type"] == "extra_forbidden":
                message = "This field isn't accepted."
            fields.setdefault(name or "body", message)
        return _fields_response(fields)

    @app.exception_handler(FieldErrors)
    async def field_errors(_request: Request, exc: FieldErrors) -> JSONResponse:
        return _fields_response(exc.fields)

    @app.exception_handler(Conflict)
    async def conflict(_request: Request, exc: Conflict) -> JSONResponse:
        return JSONResponse(status_code=409, content=error_body(exc.message, failure("conflict"), **exc.data))

    @app.exception_handler(BrokerError)
    async def broker_error(_request: Request, exc: BrokerError) -> JSONResponse:
        return broker_error_response(exc)

    @app.exception_handler(VaultError)
    async def vault_error(_request: Request, exc: VaultError) -> JSONResponse:
        return JSONResponse(status_code=409, content=error_body(str(exc), failure("conflict")))

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, str):
            content = error_body(exc.detail, failure(http_kind(exc.status_code)))
        else:
            message = f"Request failed (HTTP {exc.status_code})."
            content = {**error_body(message, failure(http_kind(exc.status_code))), "detail": exc.detail}
        return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)
