"""HTTP session wrapper for one create-flow harness run."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

import httpx
from creation.harness.http_util import (
    HOSTED_POST_OFF_HINT,
    RETRY_ATTEMPTS,
    ApiRefused,
    ServerBusy,
    api_error_text,
    api_headers,
    hosted_post_off,
    poll_until_terminal,
    save_json,
    send_with_retries,
    server_busy,
    transient_status,
)

#: The compiled provider prompt is core-team only on the server (403 for operator
#: tokens). This kit never asks for it; the take's facts come from ``take-facts``.
PROVIDER_SPEC_SEGMENT = "/provider-spec"

#: Seconds between two reads of a running job (generation speed plan item 04, 30 Oct 2026).
#: Was 15 s: a finished step sat unseen for 7.5 s on average, up to 15 s, before the kit
#: moved on. 3 s is still slower than the app, which reads the same job routes every 2 s.
JOB_POLL_SECONDS = 3.0

#: The server's API description: read once per session, never retried.
OPENAPI_PATH = "/openapi.json"

#: The most the whole API description may take to arrive; past it the deploy reads as unknown.
OPENAPI_DEADLINE_SECONDS = 30.0

#: The most a connection to the server may take to open.
CONNECT_TIMEOUT_SECONDS = 15.0


class DramaApiRunSession:
    """One production drama API walk with JSON artefacts and JSONL run log."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        out_dir: Path,
        session_id: str | None = None,
        idempotency_prefix: str | None = None,
        poll_interval_seconds: float = JOB_POLL_SECONDS,
        client_timeout: float = 180.0,
        log_name: str = "run.log",
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Bind credentials, output directory, and correlation ids for one run.

        Parameters
        ----------
        base_url
            Drama generation service origin.
        token
            Service bearer token.
        out_dir
            Directory for numbered JSON artefacts and the run log.
        session_id
            ``X-Drama-Session-Id``; generated when omitted.
        idempotency_prefix
            Prefix for ``Idempotency-Key`` values; generated when omitted.
        poll_interval_seconds
            Sleep between job poll requests (:data:`JOB_POLL_SECONDS`).
        client_timeout
            HTTP client timeout in seconds.
        log_name
            Filename for append-only JSONL phase log under ``out_dir``.
        sleep
            Wait between retries of a read the server answered 502/503/504 (injected in tests).
        """
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.out = out_dir
        self.session_id = session_id or f"create-flow-{uuid.uuid4().hex[:12]}"
        self.prefix = idempotency_prefix or f"create-flow-{uuid.uuid4().hex[:8]}"
        self.poll_interval_seconds = poll_interval_seconds
        self._log_name = log_name
        self.client = httpx.Client(
            timeout=httpx.Timeout(client_timeout, connect=CONNECT_TIMEOUT_SECONDS)
        )
        self.sleep = sleep
        self._openapi: tuple[int, Any] | None = None

    def url(self, path: str) -> str:
        """Join a drama API path against the configured base URL.

        Raises
        ------
        PermissionError
            For any ``/provider-spec`` path: the compiled prompt stays on the
            server. Read ``GET /v1/jobs/{id}/take-facts`` instead.
        """
        if PROVIDER_SPEC_SEGMENT in path.split("?", 1)[0]:
            raise PermissionError(
                "provider-spec is core-team only and this kit never fetches it; "
                "use GET /v1/jobs/{take_job_id}/take-facts and hand the core team the take job id"
            )
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def headers(
        self, idempotency_key: str | None = None, *, read: bool = False
    ) -> dict[str, str]:
        """Build request headers for this session."""
        headers = api_headers(
            self.token, self.session_id, idempotency_key=idempotency_key
        )
        if read:
            headers.pop("Content-Type", None)
        return headers

    def emit(self, phase: str, **payload: Any) -> None:
        """Append one JSON log line to stdout and ``out_dir / log_name``."""
        record = {"phase": phase, "ts": time.time(), **payload}
        line = json.dumps(record, default=str)
        print(line, flush=True)
        self.out.mkdir(parents=True, exist_ok=True)
        with (self.out / self._log_name).open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def save(self, name: str, payload: Any) -> None:
        """Write one JSON artefact under ``out_dir``."""
        save_json(self.out / name, payload)

    def _read(
        self, path: str, *, attempts: int | None = None, timeout: float | None = None
    ) -> httpx.Response:
        """GET ``path``, asking again on 502/503/504 or a dropped connection (a read is safe to repeat)."""

        url = self.url(path)
        retries = {} if attempts is None else {"attempts": attempts}
        request = {} if timeout is None else {"timeout": timeout}
        return send_with_retries(
            lambda: self.client.get(url, headers=self.headers(read=True), **request),
            sleep=self.sleep,
            **retries,
        )

    def _ok(self, response: httpx.Response) -> dict[str, Any]:
        if response.is_success:
            return response.json()
        try:
            detail: Any = response.json()
        except ValueError:
            detail = response.text
        if hosted_post_off(response.status_code, detail, str(response.request.url)):
            raise SystemExit(
                f"HTTP {response.status_code} {response.request.method} {response.request.url}: {HOSTED_POST_OFF_HINT}"
            )
        if transient_status(response.status_code, detail, str(response.request.url)):
            # A busy server is not a failed desk: ``step`` leaves the desk where it
            # was and the same command resumes (L-20261005-21). Reads were already
            # asked again; a write is sent once (it may start paid work).
            method = response.request.method
            raise ServerBusy(
                server_busy(
                    response.status_code,
                    method,
                    response.request.url.path,
                    repeated=method == "GET",
                    attempts=RETRY_ATTEMPTS,
                    detail=detail,
                )
            )
        hint = ""
        error = detail.get("error") if isinstance(detail, dict) else None
        if isinstance(error, dict) and error.get("code") == "pitch_not_approved":
            # The server holds paid work until the episode's card has its yes.
            hint = (
                " Show the human the card (`fictora-produce pitch --desk D --episode N`); after their yes, "
                "`fictora-produce approve --desk D --gate pitch --episode N`, then run the same command again."
            )
        raise ApiRefused(
            f"HTTP {response.status_code} {response.request.method} {response.request.url}: "
            f"{api_error_text(detail)}{hint}",
            status=response.status_code,
            body=detail,
        )

    def get(self, path: str) -> dict[str, Any]:
        """GET a drama API path and return JSON (502/503/504 and drops are asked again first)."""
        return self._ok(self._read(path))

    def get_optional(
        self, path: str, *, attempts: int | None = None, timeout: float | None = None
    ) -> tuple[int, Any]:
        """GET a drama API path without raising on an error status.

        Parameters
        ----------
        path
            Drama API path.
        attempts
            Tries in all; the shared retry policy when ``None``.
        timeout
            Request timeout in seconds; the client's when ``None``.

        Returns
        -------
        tuple[int, Any]
            HTTP status and the parsed JSON body (text when it is not JSON).
            :data:`OPENAPI_PATH` is read once per session (``attempts`` and
            ``timeout`` do not apply); ``(0, None)`` when it did not arrive.
        """
        if path == OPENAPI_PATH:
            if self._openapi is None:
                self._openapi = self._read_openapi()
            return self._openapi
        response = self._read(path, attempts=attempts, timeout=timeout)
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        return response.status_code, body

    def _read_openapi(self) -> tuple[int, Any]:
        """Read the API description once within :data:`OPENAPI_DEADLINE_SECONDS`; ``(0, None)`` when it does not arrive."""

        ends_at = time.monotonic() + OPENAPI_DEADLINE_SECONDS
        try:
            with self.client.stream(
                "GET",
                self.url(OPENAPI_PATH),
                headers=self.headers(read=True),
                timeout=httpx.Timeout(10.0, connect=CONNECT_TIMEOUT_SECONDS),
            ) as response:
                chunks: list[bytes] = []
                # httpx's read timeout is per read: a trickle never trips it.
                for chunk in response.iter_bytes():
                    if time.monotonic() > ends_at:
                        self.emit("openapi_unreadable", reason="deadline")
                        return 0, None
                    chunks.append(chunk)
                status = response.status_code
        except httpx.HTTPError as exc:
            self.emit("openapi_unreadable", reason=type(exc).__name__)
            return 0, None
        try:
            return status, json.loads(b"".join(chunks))
        except ValueError:
            return status, None

    def post(
        self, path: str, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """POST JSON to a drama API path.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object.
        idempotency_key
            Optional ``Idempotency-Key``.

        Returns
        -------
        dict[str, Any]
            Parsed JSON body.
        """

        return self._ok(
            self.client.post(
                self.url(path), headers=self.headers(idempotency_key), json=body
            ),
        )

    def post_optional(
        self, path: str, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> tuple[int, Any]:
        """POST JSON without raising on an error status, for a caller that answers a refusal itself.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object.
        idempotency_key
            Optional ``Idempotency-Key``.

        Returns
        -------
        tuple[int, Any]
            HTTP status and the parsed JSON body (text when it is not JSON).
        """

        response = self.client.post(
            self.url(path), headers=self.headers(idempotency_key), json=body
        )
        try:
            answer: Any = response.json()
        except ValueError:
            answer = response.text
        return response.status_code, answer

    def put(
        self, path: str, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """PUT JSON to a drama API path.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object.
        idempotency_key
            Optional ``Idempotency-Key`` (the take trim route requires one).

        Returns
        -------
        dict[str, Any]
            Parsed JSON body.
        """

        return self._ok(
            self.client.put(
                self.url(path), headers=self.headers(idempotency_key), json=body
            )
        )

    def put_optional(
        self, path: str, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> tuple[int, Any]:
        """PUT JSON without raising on an error status, for a caller that answers a refusal itself.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object.
        idempotency_key
            Optional ``Idempotency-Key``.

        Returns
        -------
        tuple[int, Any]
            HTTP status and the parsed JSON body (text when it is not JSON).
        """

        response = self.client.put(
            self.url(path), headers=self.headers(idempotency_key), json=body
        )
        try:
            answer: Any = response.json()
        except ValueError:
            answer = response.text
        return response.status_code, answer

    def patch(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """PATCH JSON to a drama API path.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object.

        Returns
        -------
        dict[str, Any]
            Parsed JSON body.
        """

        return self._ok(
            self.client.patch(self.url(path), headers=self.headers(), json=body)
        )

    def patch_optional(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        """PATCH JSON without raising on an error status, for a caller that answers a refusal itself.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object.

        Returns
        -------
        tuple[int, Any]
            HTTP status and the parsed JSON body (text when it is not JSON).
        """

        response = self.client.patch(self.url(path), headers=self.headers(), json=body)
        try:
            answer: Any = response.json()
        except ValueError:
            answer = response.text
        return response.status_code, answer

    def delete(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """DELETE a drama API path with a JSON body.

        Parameters
        ----------
        path
            Drama API path.
        body
            JSON object (the spine version, for look notes).

        Returns
        -------
        dict[str, Any]
            Parsed JSON body.
        """

        return self._ok(
            self.client.request(
                "DELETE", self.url(path), headers=self.headers(), json=body
            )
        )

    def delete_optional(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> tuple[int, Any]:
        """DELETE without raising on an error status, for a caller that answers a refusal itself.

        Parameters
        ----------
        path
            Drama API path.
        body
            Optional JSON object.
        idempotency_key
            Optional ``Idempotency-Key``.

        Returns
        -------
        tuple[int, Any]
            HTTP status and the parsed JSON body (text when it is not JSON).
        """

        response = self.client.request(
            "DELETE", self.url(path), headers=self.headers(idempotency_key), json=body
        )
        try:
            answer: Any = response.json()
        except ValueError:
            answer = response.text
        return response.status_code, answer

    def poll_job(
        self,
        job_id: str,
        *,
        label: str,
        video_route: bool,
        deadline_seconds: float,
    ) -> dict[str, Any]:
        """Poll a plan, cast, boards, or video job until terminal."""
        path = (
            f"/v1/video-generations/{job_id}" if video_route else f"/v1/jobs/{job_id}"
        )
        return poll_until_terminal(
            self.client,
            url=self.url(path),
            headers=self.headers(read=True),
            emit=lambda phase, **payload: self.emit(f"poll_{label}", **payload),
            label=label,
            deadline_seconds=deadline_seconds,
            interval_seconds=self.poll_interval_seconds,
            job_id=job_id,
            desk=self.desk_hint(),
        )

    def desk_hint(self) -> str | None:
        """The desk this run writes under (``<desk>/epNN/api``), for commands the kit prints; else ``None``."""

        out = self.out
        if out.name == "api" and re.fullmatch(r"ep\d+", out.parent.name):
            return str(out.parent.parent)
        return None

    def spine(self, spine_id: str) -> dict[str, Any]:
        """Fetch the latest story spine snapshot."""
        return self.get(f"/v1/spines/{spine_id}")
