import http
from collections.abc import Awaitable, Callable, Collection

import fastapi
import structlog
from starlette import types
from starlette.middleware import base as starlette_base

from app.lib.web import errors, server
from app.specs import adminapi as spec
from app.tasks.preview_api.api import TasksPreviewAPI


class _InternalTokenMiddleware(starlette_base.BaseHTTPMiddleware):
    def __init__(
        self,
        app: types.ASGIApp,
        *,
        token: str,
        secured_paths: Collection[str],
    ) -> None:
        self._token = token
        self._secured_paths = frozenset(secured_paths)
        super().__init__(app)

    async def dispatch(
        self,
        request: fastapi.Request,
        call_next: Callable[[fastapi.Request], Awaitable[fastapi.Response]],
    ) -> fastapi.Response:
        if request.url.path in self._secured_paths:
            auth = request.headers.get("Authorization", "")
            expected = f"Bearer {self._token}"
            if not self._token or auth != expected:
                err = errors.UnauthorizedError("Invalid or missing internal token")
                return fastapi.responses.JSONResponse(err.dict(), status_code=err.status())
        return await call_next(request)


class Server(server.WebServer):
    def __init__(
        self,
        api: TasksPreviewAPI,
        config: server.ServerConfig,
        logger: structlog.stdlib.BoundLogger,
        *,
        auth_enabled: bool = True,
        internal_token: str = "",
    ) -> None:
        routes: list[server.Route] = [
            server.Route(
                "/v1/previews/structured-upload",
                http.HTTPMethod.POST,
                api.preview_structured_upload,
                "Preview structured catalog upload",
                requires_auth=True,
            ),
            server.Route(
                "/v1/previews/crossmatch",
                http.HTTPMethod.POST,
                api.preview_crossmatch,
                "Preview crossmatch",
                requires_auth=True,
            ),
            server.Route(
                "/v1/previews/select-crossmatch",
                http.HTTPMethod.POST,
                api.preview_select_crossmatch,
                "Preview select crossmatch",
                requires_auth=True,
            ),
            server.Route(
                "/v1/previews/submit-crossmatch",
                http.HTTPMethod.POST,
                api.preview_submit_crossmatch,
                "Preview submit crossmatch",
                requires_auth=True,
            ),
            server.Route(
                "/v1/previews/submit-crossmatch-v2",
                http.HTTPMethod.POST,
                api.preview_submit_crossmatch_v2,
                "Preview submit crossmatch v2",
                requires_auth=True,
            ),
            server.Route(
                "/v1/previews/submit-crossmatch-manual",
                http.HTTPMethod.POST,
                api.preview_submit_crossmatch_manual,
                "Preview submit crossmatch manual",
                requires_auth=True,
            ),
        ]
        super().__init__(routes, config, logger, auth_enabled=auth_enabled)

        internal_handlers = [
            ("/internal/v1/previews/structured-upload", api.preview_structured_upload),
            ("/internal/v1/previews/crossmatch", api.preview_crossmatch),
            ("/internal/v1/previews/select-crossmatch", api.preview_select_crossmatch),
            ("/internal/v1/previews/submit-crossmatch", api.preview_submit_crossmatch),
            ("/internal/v1/previews/submit-crossmatch-v2", api.preview_submit_crossmatch_v2),
            ("/internal/v1/previews/submit-crossmatch-manual", api.preview_submit_crossmatch_manual),
        ]
        for path, handler in internal_handlers:
            self.app.add_api_route(
                path=path,
                endpoint=handler,
                methods=[http.HTTPMethod.POST],
                include_in_schema=False,
                response_model_exclude_none=True,
                response_model_exclude_unset=True,
            )

        def validate_submit_crossmatch_v2(request: spec.SubmitCrossmatchV2Params) -> fastapi.Response:
            api.validate_submit_crossmatch_v2(request)
            return fastapi.Response(status_code=204)

        self.app.add_api_route(
            path="/internal/v1/validate/submit-crossmatch-v2",
            endpoint=validate_submit_crossmatch_v2,
            methods=[http.HTTPMethod.POST],
            include_in_schema=False,
            status_code=204,
        )

        internal_paths = [path for path, _ in internal_handlers] + ["/internal/v1/validate/submit-crossmatch-v2"]
        self.app.add_middleware(
            _InternalTokenMiddleware,
            token=internal_token,
            secured_paths=internal_paths,
        )
