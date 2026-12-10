import traceback
from collections.abc import Awaitable, Callable

import fastapi
import structlog
from starlette import types
from starlette.middleware import base as middlewares

from app.lib.web import errors


class ExceptionMiddleware(middlewares.BaseHTTPMiddleware):
    def __init__(
        self,
        app: types.ASGIApp,
        logger: structlog.stdlib.BoundLogger,
    ) -> None:
        self.logger = logger

        super().__init__(app)

    async def dispatch(
        self,
        request: fastapi.Request,
        call_next: Callable[[fastapi.Request], Awaitable[fastapi.Response]],
    ):
        try:
            return await call_next(request)
        except errors.APIError as e:
            exc = e
            traceback.print_tb(e.__traceback__)
            data = {"type": type(exc).__name__, "error": str(exc)}
            self.logger.exception("Got exception", **data)
        except Exception:
            traceback.print_exc()
            self.logger.exception("Got unexpected exception")
            exc = errors.InternalError("internal server error")

        return fastapi.responses.JSONResponse(exc.dict(), status_code=exc.status())
