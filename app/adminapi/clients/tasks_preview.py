import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import TypeVar, final

import pydantic

from app.lib.web import errors
from app.specs import adminapi as spec

_T = TypeVar("_T", bound=pydantic.BaseModel)


class _PassthroughAPIError(errors.APIError):
    def __init__(self, payload: Mapping[str, object]) -> None:
        self._code = str(payload.get("code", errors.INTERNAL_ERROR_CODE))
        status = payload.get("status", 500)
        self._status = int(status) if isinstance(status, (int, float, str)) else 500
        self._message = str(payload.get("message", ""))
        self._payload = dict(payload)

    def data(self) -> tuple[str, int, str]:
        return (self._code, self._status, self._message)

    def dict(self) -> dict:
        return dict(self._payload)


@final
class TasksPreviewClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        timeout_seconds: float = 120.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout_seconds

    def preview_structured_upload(
        self, request: spec.PreviewStructuredUploadRequest
    ) -> spec.PreviewStructuredUploadResponse:
        return self._post_data(
            "/internal/v1/previews/structured-upload",
            request,
            spec.PreviewStructuredUploadResponse,
        )

    def preview_crossmatch(self, request: spec.PreviewCrossmatchRequest) -> spec.PreviewCrossmatchResponse:
        return self._post_data(
            "/internal/v1/previews/crossmatch",
            request,
            spec.PreviewCrossmatchResponse,
        )

    def preview_select_crossmatch(
        self, request: spec.PreviewSelectCrossmatchRequest
    ) -> spec.PreviewSelectCrossmatchResponse:
        return self._post_data(
            "/internal/v1/previews/select-crossmatch",
            request,
            spec.PreviewSelectCrossmatchResponse,
        )

    def preview_submit_crossmatch(
        self, request: spec.PreviewSubmitCrossmatchRequest
    ) -> spec.PreviewSubmitCrossmatchResponse:
        return self._post_data(
            "/internal/v1/previews/submit-crossmatch",
            request,
            spec.PreviewSubmitCrossmatchResponse,
        )

    def preview_submit_crossmatch_v2(
        self, request: spec.PreviewSubmitCrossmatchV2Request
    ) -> spec.PreviewSubmitCrossmatchV2Response:
        return self._post_data(
            "/internal/v1/previews/submit-crossmatch-v2",
            request,
            spec.PreviewSubmitCrossmatchV2Response,
        )

    def preview_submit_crossmatch_manual(
        self, request: spec.PreviewSubmitCrossmatchManualRequest
    ) -> spec.PreviewSubmitCrossmatchManualResponse:
        return self._post_data(
            "/internal/v1/previews/submit-crossmatch-manual",
            request,
            spec.PreviewSubmitCrossmatchManualResponse,
        )

    def validate_submit_crossmatch_v2(self, request: spec.SubmitCrossmatchV2Params) -> None:
        self._request("POST", "/internal/v1/validate/submit-crossmatch-v2", request, expect_empty=True)

    def _post_data(self, path: str, body: pydantic.BaseModel, response_type: type[_T]) -> _T:
        payload = self._request("POST", path, body)
        if not isinstance(payload, dict) or "data" not in payload:
            raise errors.InternalError("tasks preview API returned an invalid response")
        try:
            return response_type.model_validate(payload["data"])
        except pydantic.ValidationError as exc:
            raise errors.InternalError("tasks preview API returned an invalid response") from exc

    def _request(
        self,
        method: str,
        path: str,
        body: pydantic.BaseModel,
        *,
        expect_empty: bool = False,
    ) -> dict[str, object] | None:
        data = json.dumps(body.model_dump(mode="json")).encode()
        request = urllib.request.Request(
            f"{self._base_url}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
                if expect_empty:
                    return None
                if not raw:
                    raise errors.InternalError("tasks preview API returned an invalid response")
                try:
                    parsed = json.loads(raw.decode())
                except json.JSONDecodeError as exc:
                    raise errors.InternalError("tasks preview API returned an invalid response") from exc
                if not isinstance(parsed, dict):
                    raise errors.InternalError("tasks preview API returned an invalid response")
                return parsed
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode()
            try:
                payload = json.loads(detail)
            except json.JSONDecodeError as parse_exc:
                raise errors.InternalError(f"tasks preview API error {exc.code}: {detail}") from parse_exc
            if isinstance(payload, dict) and "code" in payload and "status" in payload and "message" in payload:
                raise _PassthroughAPIError(payload) from exc
            raise errors.InternalError(f"tasks preview API error {exc.code}: {detail}") from exc
        except TimeoutError as exc:
            raise errors.InternalError("tasks preview API request timed out") from exc
        except urllib.error.URLError as exc:
            raise errors.InternalError(f"tasks preview API unreachable: {exc}") from exc
