"""HTTP helpers shared by create-flow harness sessions."""

from __future__ import annotations

import json
import random
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Callable, Protocol

import httpx

from creation.harness.board_edit_refusal import board_edit_choice
from creation.harness.minor_scene_refusal import minor_scene_fix, says_minor_scene
from creation.harness.raw_error_detail import raw_detail_line

_TERMINAL = frozenset({"completed", "failed", "cancelled"})

#: A running job whose ``updated_at`` and ``progress`` have not moved for this long
#: gets a plain "it may be stuck" warning (and again every this long). Never cancels.
STALE_JOB_SECONDS = 600.0


class PollClock(Protocol):
    """What the poll loop needs from a clock (``time`` itself, or a fake in tests)."""

    def monotonic(self) -> float:
        """Seconds on a clock that never goes back."""
        ...

    def sleep(self, seconds: float) -> None:
        """Wait ``seconds``."""
        ...


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: Any) -> datetime | None:
    """Read an ISO-8601 ``updated_at`` as UTC; ``None`` when it is not one."""

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def stale_job_warning(
    *, minutes: int, last_update: datetime, job_id: str | None, desk: str | None
) -> str:
    """The plain warning for a job the server has stopped updating.

    Parameters
    ----------
    minutes
        Whole minutes since the job last changed.
    last_update
        When it last changed (UTC).
    job_id
        The job, for the cancel command (``<id>`` when unknown).
    desk
        The desk, for the cancel command (``D`` when unknown).

    Returns
    -------
    str
        One line to show the operator.
    """

    return (
        f"The server has not updated this job for {minutes} min "
        f"(last update {last_update.astimezone(timezone.utc):%H:%M} UTC). It may be stuck: "
        "check `fictora-produce status`; stop it with "
        f"`fictora-produce cancel-job --desk {desk or 'D'} --job-id {job_id or '<id>'}`."
    )


def _print_warning(message: str) -> None:
    print(f"WARNING: {message}", file=sys.stderr, flush=True)


def _print_steps(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


#: How each step state prints (fictora-drama ``making_steps``; the app draws the same states).
_STEP_MARKS = {"done": "✓", "running": "⠋", "upcoming": "○", "failed": "✕"}


def format_wait_steps(payload: dict[str, Any]) -> str | None:
    """The server's steps for a long wait, one line each, or ``None`` when it sent none.

    The server owns the steps, their words and their states (fictora-drama
    ``making_steps``, founder design 25 Oct 2026); the kit prints them as they
    come, e.g. ``✓ Filming your scenes 3 of 3`` then ``⠋ Editing it together``.
    A step's pictures (the cast step) print indented under it. Once the run
    ended, the server's one failure sentence or its folded line follows.

    Parameters
    ----------
    payload
        A ``/v1/video-generations/{id}`` or ``/v1/jobs/{id}`` body.

    Returns
    -------
    str | None
        The lines to print, or ``None`` for an older server (no ``steps``).
    """

    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps:
        return None
    lines: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        mark = _STEP_MARKS.get(str(step.get("state")), "·")
        detail = f" {step['detail']}" if step.get("detail") else ""
        lines.append(f"{mark} {step.get('label', '')}{detail}")
        for item in step.get("items") or []:
            if isinstance(item, dict):
                lines.append(
                    f"    {_STEP_MARKS.get(str(item.get('state')), '·')} {item.get('label', '')}"
                )
    if payload.get("failed_message"):
        lines.append(str(payload["failed_message"]))
    elif payload.get("done_summary"):
        lines.append(str(payload["done_summary"]))
    return "\n".join(lines)


#: The request header a client announces what it can show in (fictora-drama ``drama_pitch_gate``).
CLIENT_CAPABILITIES_HEADER = "X-Drama-Client-Capabilities"
#: What the kit announces: it shows the server's pitch card, and the music question for
#: video models that make their own music (``video-model-music-1``, the music-feeling route).
CLIENT_CAPABILITIES = "pitch-card-1,video-model-music-1"


def api_headers(
    token: str,
    session_id: str,
    idempotency_key: str | None = None,
) -> dict[str, str]:
    """Build standard drama generation API request headers.

    Parameters
    ----------
    token
        Service bearer token.
    session_id
        Drama session correlation id.
    idempotency_key
        Optional idempotency key for mutating requests.

    Returns
    -------
    dict[str, str]
        Headers suitable for drama generation HTTP calls.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Drama-Session-Id": session_id,
        "Content-Type": "application/json",
        "Accept": "application/json",
        # The kit shows the server's pitch card and approves it there, so the
        # server holds paid drawing and filming until the card's yes (decision
        # A, 21 Oct 2026). An episode already on its boards is never held.
        CLIENT_CAPABILITIES_HEADER: CLIENT_CAPABILITIES,
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def save_json(path: Path, payload: Any) -> None:
    """Write JSON payload to ``path``, creating parent directories as needed.

    Parameters
    ----------
    path
        Destination file.
    payload
        JSON-serializable value.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


def resolve_session_id(*, env_session: str | None) -> str:
    """Resolve a drama session id from env or generate a harness id.

    Parameters
    ----------
    env_session
        Value of ``FICTORA_DRAMA_GENERATION_SESSION_ID`` when set.

    Returns
    -------
    str
        Non-empty session id.
    """
    if env_session and env_session.strip():
        return env_session.strip()
    return f"create-flow-{uuid.uuid4().hex[:12]}"


HOSTED_POST_OFF_HINT = (
    "Hosted post-production is switched off on the Drama API (hosted_post_off). This is not an outage and "
    "nothing to retry: finish the take on this laptop with `uv run fictora-produce finish --desk <desk>` "
    "(sound effects, music, mix, captions, mark)."
)


def hosted_post_off(status_code: int, detail: Any, url: str = "") -> bool:
    """True when a response is the API refusing hosted post-production.

    The API answers ``409 hosted_post_off``; older deployments answered the
    post-production route with a bare ``503 restate_unavailable``. A 503 on any
    other route is a real outage and is not matched.

    Parameters
    ----------
    status_code
        HTTP status.
    detail
        Parsed JSON body (or text).
    url
        Request URL.

    Returns
    -------
    bool
        Whether the operator should run ``finish`` instead.
    """

    error = detail.get("error") if isinstance(detail, dict) else None
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    if code == "hosted_post_off" or (
        status_code == 409 and "hosted_post_off" in str(detail)
    ):
        return True
    return (
        status_code == 503
        and "post-production" in url
        and code in {"restate_unavailable", ""}
    )


def http_error_message(response: httpx.Response, detail: Any) -> str:
    """The ``SystemExit`` text for a failed response (hosted-post refusals point at ``finish``)."""

    url = str(response.request.url) if response.request is not None else ""
    if hosted_post_off(response.status_code, detail, url):
        return f"HTTP {response.status_code}: {HOSTED_POST_OFF_HINT}"
    hold = voices_hold_text(detail)
    if hold is not None:
        return hold
    return f"HTTP {response.status_code}: {api_error_text(detail)}"


#: The server's refusal of a take whose board is still a shot-clips grid (fictora-drama #914).
SHOT_CLIPS_BOARD_CODE = "shot_clips_board"
#: What the operator does about it, in plain words.
SHOT_CLIPS_BOARD_FIX = (
    "This take's board was drawn for shot clips, which were removed. Redraw the board first "
    "(`fictora-produce redraw-board --desk <desk> --episode N --take tK`), approve it, then film again. "
    "Nothing was filmed or charged."
)


#: The server's hold on a film while a character's voice waits for the human's yes (fictora-drama #1131).
VOICES_NOT_APPROVED_CODE = "voices_not_approved"


def voices_hold(body: Any) -> dict[str, Any] | None:
    """The ``error`` of a ``409 voices_not_approved`` answer (or failed job), or ``None`` for anything else."""

    if not isinstance(body, Mapping):
        return None
    error = body.get("error") if isinstance(body.get("error"), Mapping) else body
    if not isinstance(error, Mapping) or error.get("code") != VOICES_NOT_APPROVED_CODE:
        return None
    return dict(error)


def voices_hold_text(body: Any, *, desk: str | Path | None = None) -> str | None:
    """The operator's words for the server's voices hold: the wait, who, and what to do. ``None`` otherwise.

    Founder, 27 Oct 2026: "call it out in app and kit, that waiting to proceed
    clear". The server's own sentence comes first (it opens "Filming is
    waiting: ..."), then each waiting character by name, then the commands
    that record the human's yes on the server. The kit keeps nothing of its
    own for this: the server holds the film and lists who it waits on.

    Parameters
    ----------
    body
        The parsed answer (``{"error": {...}}``) or the bare ``error``.
    desk
        The desk for the commands; ``<desk>`` when the caller has none.

    Returns
    -------
    str | None
        Plain lines, no JSON, no stack trace.
    """

    error = voices_hold(body)
    if error is None:
        return None
    details = error.get("details") if isinstance(error.get("details"), Mapping) else {}
    names = [str(name) for name in details.get("names") or [] if str(name).strip()]
    if not names:
        names = [
            str(cid)
            for cid in details.get("pending_cast_ids") or []
            if str(cid).strip()
        ]
    said = str(error.get("message") or "").strip() or (
        "Filming is waiting: these characters need the human's yes on their voices."
    )
    where = str(desk) if desk is not None else "<desk>"
    first = names[0] if names else "NAME"
    lines = [
        said,
        "Nothing was filmed or charged.",
        "Waiting on:" if names else "Waiting on the characters the Voices step lists.",
        *(f"  - {name}" for name in names),
        "What to do (play each voice to the human first):",
        f"  Keep them as they are: fictora-produce voice --desk {where} --keep-all --heard",
        f'  Or keep one: fictora-produce voice --desk {where} --cast "{first}" --keep --heard',
        f'  Or hear others and pick: fictora-produce voice --desk {where} --cast "{first}" --audition, then --pick N',
        "Then film again.",
        f"(server code: {VOICES_NOT_APPROVED_CODE})",
    ]
    return "\n".join(lines)


#: The server's 409 code when a request names a video model the story may not film on (one model
#: per story after its first episode; after a model move, new episodes film on the new model).
VIDEO_LANE_LOCKED = "video_lane_locked"
VIDEO_LANE_LOCKED_FIX = (
    "Nothing was filmed or charged. The server picks this story's video model, and this kit sends "
    "none for a story that already exists, so filming again follows the server's model. Do not "
    "re-bind the desk with --video-lane. A story on HappyWan moves to Wan 3.0 with "
    "`fictora-produce video-model --desk DESK --to wan-3-0`; any other change needs a new story."
)


def envelope_error(body: Any) -> Mapping[str, Any] | None:
    """The server's ``error`` object (or a FastAPI ``detail`` object), or ``None``.

    Parameters
    ----------
    body
        Parsed response body (or raw text).

    Returns
    -------
    Mapping[str, Any] | None
        The object carrying ``code`` and ``message``, when there is one.
    """
    if not isinstance(body, Mapping):
        return None
    error = body.get("error") or body.get("detail")
    return error if isinstance(error, Mapping) else None


def envelope_code(body: Any) -> str | None:
    """The refusal's ``code``, or ``None`` when the body carries none.

    Parameters
    ----------
    body
        Parsed response body (or raw text).

    Returns
    -------
    str | None
        The error code.
    """
    error = envelope_error(body)
    return str(error["code"]) if error and error.get("code") else None


def older_server(status: int, body: Any) -> bool:
    """Whether a 404 came from a server without the route (no error code) rather than a refusal.

    Parameters
    ----------
    status
        HTTP status.
    body
        Parsed response body (or raw text).

    Returns
    -------
    bool
        ``True`` for a bare 404.
    """
    return status == 404 and envelope_code(body) is None


def api_error_text(body: Any) -> str:
    """Say what the server refused, from its error envelope, in one line.

    The API answers ``{"error": {"code", "message", "details"}, "request_id"}``.
    A 409 or 422 carries the real rule in ``code``, ``message`` and ``details``
    (a take missing an approved line, an authoring rule, why an enrol
    conflicts); this keeps all three instead of a bare status.

    Parameters
    ----------
    body
        Parsed response body (or raw text).

    Returns
    -------
    str
        ``code: message (details …) [request_id]`` or the raw body when it is not an envelope;
        a ``minor_in_intimate_scene`` refusal adds a line per scene with its fix.
    """
    if not isinstance(body, dict):
        return str(body)[:2000]
    hold = voices_hold_text(body)
    if hold is not None:
        # fictora-drama #1131: a voices hold reads as a plain wait, not a refusal dump.
        return hold
    error = body.get("error") if isinstance(body.get("error"), dict) else body
    code = error.get("code")
    message = error.get("message")
    if not code and not message:
        return json.dumps(body, default=str)[:2000]
    text = f"{code or 'error'}: {message or ''}".rstrip(": ")
    details = error.get("details")
    if details:
        text += (
            f" (details {json.dumps(details, default=str, ensure_ascii=False)[:1200]})"
        )
    if body.get("request_id"):
        text += f" [request {body['request_id']}]"
    if says_minor_scene(code, message):
        # fictora-drama #562: name each scene and child and how to fix it, wherever the refusal comes from.
        text += "\n" + minor_scene_fix(details if isinstance(details, dict) else None)
    # fictora-drama #641: a board drawn before a script edit; the commands that clear it.
    choice = board_edit_choice(code, details if isinstance(details, dict) else None)
    if choice is not None:
        text += "\n" + choice
    if code == SHOT_CLIPS_BOARD_CODE:
        # Shot clips were removed (fictora-drama #914): a board still drawn as a shot-clips grid films nothing.
        text += "\n" + SHOT_CLIPS_BOARD_FIX
    if code == VIDEO_LANE_LOCKED:
        text += "\n" + VIDEO_LANE_LOCKED_FIX
    raw = raw_detail_line(error)
    if raw is not None:
        text += "\n" + raw
    return text


def describe_job_error(job: dict[str, Any]) -> str:
    """Say why a job ended, from its ``error`` (code, message, the first rule details).

    Parameters
    ----------
    job
        Terminal ``GET /v1/jobs/{id}`` or ``/v1/video-generations/{id}`` body.

    Returns
    -------
    str
        ``status code: message (details …)``; ``status (no error detail)`` when there is none.
    """
    status = str(job.get("status") or "unknown")
    for key in ("error", "failure"):
        error = job.get(key)
        if isinstance(error, dict) and (error.get("code") or error.get("message")):
            text = f"{status} {api_error_text(error)}"
            retry = draft_retry_line(error)
            return f"{text}\n{retry}" if retry else text
        if error:
            return f"{status} {str(error)[:1200]}"
    return f"{status} (no error detail)"


#: What one more draft costs, in the operator's words (L-20261001-12).
DRAFT_RETRY_COST = "one more writing run, the same cost as a manual retry; no pictures, voices or video are made in a draft"


def server_already_retried(job_or_error: Mapping[str, Any]) -> bool:
    """Whether the server already wrote this failed draft a second time on its own.

    The server redrafts once when a draft fails in a way a fresh draft usually
    fixes and says so on the job error's ``details.auto_retried``
    (L-20261001-12). The kit then never retries it on its own again.

    Parameters
    ----------
    job_or_error
        A terminal job body, or its ``error``.

    Returns
    -------
    bool
        ``True`` only when ``details.auto_retried`` is true.
    """
    error = job_or_error.get("error")
    error = error if isinstance(error, Mapping) else job_or_error
    details = error.get("details")
    return isinstance(details, Mapping) and details.get("auto_retried") is True


def draft_retry_line(error: Mapping[str, Any]) -> str | None:
    """Say, in one plain line, why a draft failed and whether to send it again.

    Read from the job error's ``details`` (``reason``, ``retry_safe``,
    ``auto_retried``; fictora-drama #542 and L-20261001-12).

    Parameters
    ----------
    error
        A terminal job's ``error``.

    Returns
    -------
    str | None
        ``Why: … Next: …``, or ``None`` when the error names no reason (a
        server without causes, or a failure that is not a draft's).
    """
    details = error.get("details")
    if not isinstance(details, Mapping) or not isinstance(details.get("reason"), str):
        return None
    why = f"Why: {details['reason']}."
    if server_already_retried(error):
        return (
            f"{why} The server already wrote this draft once more on its own ({DRAFT_RETRY_COST}) "
            "and it failed again, so the kit does not retry it on its own. "
            "Next: run the same command once more by hand, or change the brief."
        )
    if details.get("retry_safe") is True:
        return f"{why} Next: one retry is safe; run the same command again ({DRAFT_RETRY_COST})."
    return (
        f"{why} Next: a retry as is fails the same way; fix what the reason says first."
    )


class ApiRefused(SystemExit):
    """A drama API refusal (an error status) that keeps the server's whole answer.

    A ``SystemExit`` with the same text as before, so every caller that catches
    those is unchanged; a caller that needs the answer's ``details`` (a
    ``line_needs_creator_choice`` refusal's ``fit_proposals``) reads ``body``
    instead of parsing the text, which cuts ``details`` short.

    Parameters
    ----------
    message
        The stop text.
    status
        The HTTP status.
    body
        The parsed answer (text when it was not JSON).
    """

    def __init__(self, message: str, *, status: int, body: Any) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class JobFailed(SystemExit):
    """A job that ended failed or cancelled, with its terminal body kept (``job``).

    Parameters
    ----------
    message
        The stop text (:func:`describe_job_error`).
    job
        The terminal job body.
    """

    def __init__(self, message: str, *, job: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.job = dict(job)


def _raise_for_status(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        detail: Any = response.json()
    except ValueError:
        detail = response.text
    raise ApiRefused(
        http_error_message(response, detail), status=response.status_code, body=detail
    )


def _payload_summary(payload: dict[str, Any]) -> str:
    summary = {
        key: payload[key]
        for key in (
            "status",
            "progress",
            "job_id",
            "spine_id",
            "error",
            "failure",
            "message",
            "code",
        )
        if key in payload
    }
    return json.dumps(summary, default=str)


class ConnectionDropped(SystemExit):
    """A poll lost the connection; the job is still on the server.

    A ``SystemExit`` like every other stop, so callers that catch those are
    unchanged; ``step`` tells it apart and leaves the desk where it was, so the
    same command picks the job up instead of the desk being marked failed.
    """


def connection_dropped(label: str, exc: BaseException) -> str:
    """The line to print when a poll loses the connection.

    The job keeps running. The same command picks it up. Nothing is charged again.

    Parameters
    ----------
    label
        What was being waited on.
    exc
        The transport error. Only its type is shown.

    Returns
    -------
    str
        The operator line.
    """

    return (
        f"The connection dropped while waiting on {label}. The job is still on the server. "
        "Run the same command again. It picks up the same job. Nothing is charged twice. "
        f"({type(exc).__name__})"
    )


#: Answers that mean "the server (or the gateway in front of it) is busy or restarting":
#: worth asking again after a wait. ``hosted_post_off`` is never one (:func:`transient_status`).
TRANSIENT_STATUSES = frozenset({502, 503, 504})
#: Tries for a request that is safe to repeat, the first one included.
RETRY_ATTEMPTS = 4
#: First wait before asking again; it doubles each time (10, 20, 40 s), jittered by a quarter.
RETRY_FIRST_WAIT_SECONDS = 10.0
#: Longest single wait, ``Retry-After`` included.
RETRY_MAX_WAIT_SECONDS = 60.0


class ServerBusy(ConnectionDropped):
    """The server kept answering 502/503/504 (busy or restarting): nothing on it was lost.

    A :class:`ConnectionDropped`, so ``step`` leaves the desk where it was (a job
    that was running is still running) and the same command picks it up.
    """


def _body_of(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text


def transient_status(status_code: int, detail: Any, url: str = "") -> bool:
    """True when an answer is a passing server outage (502, 503, 504) worth asking again.

    Parameters
    ----------
    status_code
        HTTP status.
    detail
        Parsed body (or text).
    url
        Request URL (a post-production ``503`` is the ``hosted_post_off`` refusal, not an outage).

    Returns
    -------
    bool
        Whether a request that is safe to repeat should be sent again after a wait.
    """

    return status_code in TRANSIENT_STATUSES and not hosted_post_off(
        status_code, detail, url
    )


def retry_wait(
    attempt: int,
    response: httpx.Response | None = None,
    *,
    rng: Callable[[], float] = random.random,
) -> float:
    """Seconds to wait before try ``attempt + 1``: the server's ``Retry-After``, else a jittered doubling.

    Parameters
    ----------
    attempt
        The try that just failed (1 for the first).
    response
        Its answer (``None`` when the connection dropped).
    rng
        Uniform ``[0, 1)`` source for the jitter.

    Returns
    -------
    float
        Wait in seconds, at most :data:`RETRY_MAX_WAIT_SECONDS`.
    """

    if response is not None:
        try:
            asked = float(response.headers.get("Retry-After", ""))
        except ValueError:
            asked = -1.0
        if asked >= 0:
            return min(RETRY_MAX_WAIT_SECONDS, asked)
    base = RETRY_FIRST_WAIT_SECONDS * 2 ** (attempt - 1)
    return min(RETRY_MAX_WAIT_SECONDS, base * (0.75 + 0.5 * rng()))


def retry_line(
    what: httpx.Response | BaseException, wait: float, attempt: int, attempts: int
) -> str:
    """The line printed before asking again: ``Server busy (HTTP 502), retrying in 20 s (2/4).``"""

    why = (
        f"Server busy (HTTP {what.status_code})"
        if isinstance(what, httpx.Response)
        else f"Connection dropped ({type(what).__name__})"
    )
    return f"{why}, retrying in {wait:.0f} s ({attempt + 1}/{attempts})."


def _print_note(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def send_with_retries(
    send: Callable[[], httpx.Response],
    *,
    attempts: int = RETRY_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] | None = _print_note,
    time_left: Callable[[], float] | None = None,
    rng: Callable[[], float] = random.random,
    retry_timeouts: bool = True,
) -> httpx.Response:
    """Send a request that is safe to repeat, asking again on 502/503/504 or a dropped connection.

    The one retry policy of the kit: up to ``attempts`` tries, waiting the
    server's ``Retry-After`` or 10, 20, 40 s (jittered), each wait announced
    through ``say``. Only for reads and for routes the server answers
    idempotently (a replayed key returns the first answer); a POST that starts
    paid work is never sent through here.

    Parameters
    ----------
    send
        Sends the request once.
    attempts
        Tries in all, the first included.
    sleep
        Wait function.
    say
        Where the "retrying in N s" line goes (stderr); ``None`` stays quiet.
    time_left
        Seconds left before the caller's own deadline; no wait runs past it.
    rng
        Jitter source.
    retry_timeouts
        Ask again after a request timed out (``False`` when the timeout already spent the caller's deadline).

    Returns
    -------
    httpx.Response
        The first answer that is not a passing outage, or the last answer when the tries run out.

    Raises
    ------
    httpx.TransportError
        When the connection still drops on the last try.
    """

    attempt = 0
    while True:
        attempt += 1
        try:
            response = send()
        except httpx.TransportError as exc:
            if not retry_timeouts and isinstance(exc, httpx.TimeoutException):
                raise
            what: httpx.Response | BaseException = exc
            response = None
        else:
            url = str(response.request.url) if response.request is not None else ""
            if response.is_success or not transient_status(
                response.status_code, _body_of(response), url
            ):
                return response
            what = response
        wait = retry_wait(attempt, response, rng=rng)
        if attempt >= attempts or (time_left is not None and wait >= time_left()):
            if response is None:
                raise what  # type: ignore[misc]
            return response
        if say is not None:
            say(retry_line(what, wait, attempt, attempts))
        sleep(wait)


def server_busy(
    status_code: int,
    method: str,
    path: str,
    *,
    repeated: bool,
    attempts: int,
    detail: Any = None,
) -> str:
    """The plain stop after a 502/503/504: what happened, that the job is safe, how to resume.

    Parameters
    ----------
    status_code
        The last answer.
    method
        Request method.
    path
        Request path (no host).
    repeated
        The kit asked again ``attempts`` times (a read); else it sent it once (it may start paid work).
    attempts
        Tries made.
    detail
        The last answer's body; its words are kept (callers match codes such as ``operator_audio_failed``).

    Returns
    -------
    str
        The operator message.
    """

    said = f" Server said: {api_error_text(detail)[:400]}" if detail else ""
    if repeated:
        return (
            f"The server stayed busy (HTTP {status_code} on {method} {path}, {attempts} tries over about "
            "a minute). Nothing was lost: a job that was running is still running on the server, and the "
            "desk was not marked failed. Run the same command again in a few minutes. It picks up the same "
            "job. Nothing is charged twice." + said
        )
    return (
        f"The server was busy (HTTP {status_code} on {method} {path}). This request can start paid work, "
        "so the kit did not send it again by itself; the server may already have started it. The desk was "
        "not marked failed. Run the same command again in a few minutes: it sends the same request key, so "
        "a job the server already started is picked up, not started or charged twice."
        + said
    )


def _get_json_with_transport_retries(
    client: httpx.Client,
    *,
    url: str,
    headers: dict[str, str],
    label: str,
    deadline: float,
    clock: PollClock = time,
) -> dict[str, Any]:
    """GET JSON from a poll URL through :func:`send_with_retries` (502/503/504 and drops).

    Parameters
    ----------
    client
        Shared HTTP client.
    url
        Absolute job status URL.
    headers
        GET headers (typically without ``Content-Type``).
    label
        Human-readable poll label for errors.
    deadline
        Monotonic time after which retries stop.
    clock
        Monotonic clock and sleep (``time``; a fake in tests).

    Returns
    -------
    dict[str, Any]
        Parsed JSON body.

    Raises
    ------
    ConnectionDropped
        When the connection still drops after the retries (the job is still on the server).
    ServerBusy
        When the server still answers 502/503/504 after the retries.
    SystemExit
        On any other HTTP error response or when the deadline has passed.
    """

    if clock.monotonic() >= deadline:
        raise SystemExit(f"timed out polling {label} after transport retries")
    try:
        response = send_with_retries(
            lambda: client.get(url, headers=headers),
            sleep=clock.sleep,
            time_left=lambda: deadline - clock.monotonic(),
        )
    except httpx.HTTPError as exc:
        raise ConnectionDropped(connection_dropped(label, exc)) from exc
    detail = None if response.is_success else _body_of(response)
    if not response.is_success and transient_status(response.status_code, detail, url):
        path = "/" + url.split("://", 1)[-1].split("/", 1)[-1]
        raise ServerBusy(
            server_busy(
                response.status_code,
                "GET",
                path,
                repeated=True,
                attempts=RETRY_ATTEMPTS,
                detail=detail,
            )
        )
    _raise_for_status(response)
    payload = response.json()
    if isinstance(payload, dict):
        return payload
    raise SystemExit(
        f"poll {label}: expected JSON object, got {type(payload).__name__}"
    )


def poll_until_terminal(
    client: httpx.Client,
    *,
    url: str,
    headers: dict[str, str],
    emit: Callable[..., None] | None,
    label: str,
    deadline_seconds: float,
    interval_seconds: float = 20.0,
    job_id: str | None = None,
    desk: str | None = None,
    stale_after_seconds: float = STALE_JOB_SECONDS,
    warn: Callable[[str], None] | None = _print_warning,
    clock: PollClock = time,
    utc_now: Callable[[], datetime] = _utc_now,
    say_steps: Callable[[str], None] | None = _print_steps,
) -> dict[str, Any]:
    """Poll a drama job URL until it reaches a terminal status or times out.

    While the job runs, its ``updated_at`` and ``progress`` are watched. When
    neither has moved for ``stale_after_seconds`` (10 minutes), one plain warning
    says the job may be stuck and how to check and cancel it, and it is said
    again every ``stale_after_seconds`` while nothing moves. The poll never
    cancels or retries on its own, and the deadline is unchanged.

    Parameters
    ----------
    client
        Shared HTTP client.
    url
        Absolute job status URL.
    headers
        GET headers (typically without ``Content-Type``).
    emit
        Optional callback invoked on each poll tick.
    label
        Human-readable poll label for errors.
    deadline_seconds
        Maximum wall time before ``SystemExit``.
    interval_seconds
        Sleep between polls.
    job_id
        The job polled, named in the stuck warning's cancel command.
    desk
        The desk, named in the stuck warning's cancel command.
    stale_after_seconds
        How long without a change before the stuck warning (and between repeats).
    warn
        Where the stuck warning goes (stderr); ``None`` stays quiet.
    clock
        Monotonic clock and sleep (``time``; a fake in tests).
    utc_now
        Wall clock for the "last update" time when the job has no ``updated_at``.
    say_steps
        Where the server's steps print each time they change (stderr); ``None`` stays quiet.

    Returns
    -------
    dict[str, Any]
        Terminal job JSON payload.

    Raises
    ------
    SystemExit
        On HTTP failure or timeout.
    """
    deadline = clock.monotonic() + deadline_seconds
    poll_headers = {
        key: value for key, value in headers.items() if key != "Content-Type"
    }
    last_payload: dict[str, Any] = {}
    seen: tuple[Any, Any] | None = None
    changed_at = clock.monotonic()
    changed_utc = utc_now()
    next_warning = changed_at + stale_after_seconds
    printed_steps: str | None = None

    while clock.monotonic() < deadline:
        payload = _get_json_with_transport_retries(
            client,
            url=url,
            headers=poll_headers,
            label=label,
            deadline=deadline,
            clock=clock,
        )
        last_payload = payload
        status = payload.get("status")
        progress = payload.get("progress")

        if emit is not None:
            emit_args: dict[str, Any] = {"status": status, "progress": progress}
            if "job_id" in payload:
                emit_args["job_id"] = payload["job_id"]
            emit(label, **emit_args)

        steps_text = format_wait_steps(payload) if say_steps is not None else None
        if steps_text is not None and steps_text != printed_steps:
            printed_steps = steps_text
            say_steps(steps_text)  # type: ignore[misc]

        if status in _TERMINAL:
            return payload

        now = clock.monotonic()
        marker = (payload.get("updated_at"), progress)
        if marker != seen:
            seen = marker
            changed_at = now
            changed_utc = _parse_utc(payload.get("updated_at")) or utc_now()
            next_warning = now + stale_after_seconds
        elif warn is not None and now >= next_warning:
            warn(
                stale_job_warning(
                    minutes=int((now - changed_at) // 60),
                    last_update=changed_utc,
                    job_id=job_id or payload.get("job_id"),
                    desk=desk,
                )
            )
            next_warning += stale_after_seconds

        clock.sleep(interval_seconds)

    raise SystemExit(
        f"timed out polling {label} after {deadline_seconds:.0f}s; last payload: {_payload_summary(last_payload)}"
    )
