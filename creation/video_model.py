"""``fictora-produce video-model``: ask the server to move a HappyWan story to Wan 3.0.

The server decides everything (who may, whether the story is on HappyWan, whether a
film run is busy) and keeps the answer. The kit sends the one request and prints
the server's own words.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

from creation.attach_story import open_session
from creation.harness.http_util import envelope_error

NOT_DONE = 2
#: Flag value to the ``video_model`` the server's route accepts.
TARGETS = {"wan-3-0": "wan_3_0"}


def video_model_path(story_id: str) -> str:
    """The server route that moves a story's video model."""

    return f"/v1/stories/{quote(story_id, safe='')}/video-model"


def refusal_text(status: int, body: Any) -> str:
    """The server's refusal, message and code unchanged."""

    error = envelope_error(body)
    if error and (error.get("message") or error.get("code")):
        message = str(error.get("message") or "")
        code = str(error.get("code") or "")
        return f"{message} ({code})" if message and code else message or code
    return f"HTTP {status}: {str(body)[:200]}"


def run_video_model(
    story_id: str,
    target: str,
    *,
    desk: Path | None = None,
    opener: Callable[[str, Path], Any] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Send ``POST /v1/stories/{id}/video-model`` and print the server's toast and lane.

    Parameters
    ----------
    story_id
        The story (spine) id.
    target
        A key of :data:`TARGETS`.
    desk
        A desk whose saved session is the caller; a fresh session when ``None``.
    opener
        ``(session_id, out_dir) -> session``; :func:`open_session` by default.
    out
        Where the toast and lane are printed.
    err
        Where a refusal is printed.

    Returns
    -------
    int
        ``0`` when the server answered, ``2`` when it refused.
    """

    out = out or sys.stdout
    err = err or sys.stderr
    if desk is not None:
        from creation.production_state import load_production

        session_id = load_production(desk.expanduser().resolve()).session_id
    else:
        session_id = f"content-ops-video-model-{uuid.uuid4().hex[:8]}"
    session = (opener or open_session)(session_id, Path.cwd())
    try:
        status, body = session.post_optional(
            video_model_path(story_id), {"video_model": TARGETS[target]}
        )
    finally:
        session.client.close()
    if status >= 300 or not isinstance(body, Mapping):
        print(refusal_text(status, body), file=err)
        return NOT_DONE
    if body.get("toast"):
        print(body["toast"], file=out)
    if body.get("video_lane"):
        print(f"Video lane: {body['video_lane']}", file=out)
    return 0
