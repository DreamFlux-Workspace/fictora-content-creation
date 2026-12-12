from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

import httpx

from creation.attach_story import open_session
from creation.harness.http_util import api_error_text, envelope_error
from creation.music_switch import NOT_DONE
from creation.production_state import load_production

#: The kit's spelling of the one target the server's endpoint accepts.
TARGETS = {"wan-3-0": "wan_3_0"}
NOT_OWNER_HINT = (
    "The server found no story this desk owns. Only the owner can move a story: a desk made "
    "with start or bind owns its story; a story attached from the creator app moves from the app."
)


def video_model_path(story_id: str) -> str:
    return f"/v1/stories/{quote(story_id, safe='')}/video-model"


def _story_id(session: Any, spine_id: str) -> tuple[str | None, str]:
    status, body = session.get_optional(f"/v1/spines/{quote(spine_id, safe='')}")
    if status >= 300 or not isinstance(body, Mapping):
        return None, f"HTTP {status}: {api_error_text(body)}"
    story_id = body.get("story_id")
    if not story_id:
        return None, "The server did not name this desk's story. Nothing was sent."
    return str(story_id), ""


def run_video_model(
    desk: Path,
    target: str,
    *,
    opener: Callable[[str, Path], Any] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Ask the server to move the desk's story to another video model and print its answer.

    Parameters
    ----------
    desk
        The desk; its saved session must own the story.
    target
        A key of ``TARGETS``.
    opener
        ``(session_id, out_dir) -> session``; ``open_session`` by default.
    out
        Where the server's toast and lane are printed.
    err
        Where a refusal is printed.

    Returns
    -------
    int
        ``0`` when the server moved the story, ``2`` otherwise.
    """

    out = out or sys.stdout
    err = err or sys.stderr
    try:
        state = load_production(desk.expanduser().resolve())
    except (FileNotFoundError, ValueError) as exc:
        print(f"{desk} is not a desk: {exc}. Nothing was sent.", file=err)
        return NOT_DONE
    if not state.spine_id:
        print(f"{desk} has no story yet. Nothing was sent.", file=err)
        return NOT_DONE
    session = (opener or open_session)(state.session_id, desk / "api")
    try:
        story_id, problem = _story_id(session, state.spine_id)
        if story_id is None:
            print(problem, file=err)
            return NOT_DONE
        status, body = session.post_optional(
            video_model_path(story_id), {"video_model": TARGETS[target]}
        )
    except httpx.HTTPError as exc:
        print(f"The server could not be reached: {exc}", file=err)
        return NOT_DONE
    finally:
        session.client.close()
    if status >= 300 or not isinstance(body, Mapping) or not body.get("video_lane"):
        print(f"HTTP {status}: {api_error_text(body)}", file=err)
        if (envelope_error(body) or {}).get("code") == "story_not_found":
            print(NOT_OWNER_HINT, file=err)
        return NOT_DONE
    if body.get("toast"):
        print(body["toast"], file=out)
    print(f"Video lane: {body['video_lane']}", file=out)
    return 0
