"""``fictora-produce cut-speed``: play a finished episode in the fast cut or the slow one.

The server (``POST /v1/spines/{spine_id}/episodes/{episode_id}/cut``) owns it: it puts the episode
together again from the takes already filmed. The kit keeps nothing; it sends the choice and prints
the server's answer. Not ``cut``, which trims a take on this kit.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from creation.capabilities import NO_CUT_CHOICE
from creation.harness.http_util import api_error_text, older_server


def run_cut_speed(
    desk: Path, *, episode: int, cut: str, whole_show: bool = False, out: Any = None
) -> str:
    """Ask the server for episode N in ``cut``. Films nothing and uses no credits.

    Parameters
    ----------
    desk
        Series desk.
    episode
        Episode ordinal.
    cut
        ``fast`` or ``slow``.
    whole_show
        Also make it the show's cut for later episodes.
    out
        Text stream.

    Returns
    -------
    str
        The printed answer.

    Raises
    ------
    CommandStopped
        When the server has no cut choice, or refuses (its reason).
    """

    from creation import episode_commands as ec
    from creation.spine_view import episode_id_for

    out = out or sys.stdout
    if episode < 1:
        raise ec.CommandStopped("--episode is 1 or more")
    desk, state, run = ec._desk_session(desk)
    try:
        episode_id = episode_id_for(run.spine(state.spine_id or ""), episode)
        # A fresh key each time: fast, slow, then fast again are three requests, and the server
        # answers "unchanged" to a repeat.
        status, answer = run.post_optional(
            f"/v1/spines/{state.spine_id}/episodes/{episode_id}/cut",
            {"cut_speed": cut, "scope": "series" if whole_show else "episode"},
            idempotency_key=f"{run.prefix}-cut-speed-{episode_id}-{uuid.uuid4().hex[:12]}",
        )
        if older_server(status, answer):
            raise ec.CommandStopped(NO_CUT_CHOICE)
        if status >= 400 or not isinstance(answer, Mapping):
            raise ec.CommandStopped(
                f"the server did not switch the cut: {api_error_text(answer)}"
            )
        text = "\n".join(_lines(answer, desk=desk, episode=episode))
        print(text, file=out)
        return text
    finally:
        run.client.close()


def _lines(answer: Mapping[str, Any], *, desk: Path, episode: int) -> list[str]:
    lines = [str(answer.get("message") or "")]
    refinish = answer.get("refinish")
    if isinstance(refinish, Mapping) and refinish.get("state") in ("queued", "running"):
        lines.append(
            f"When it is ready, fetch it with: fictora-produce pull-episodes --desk {desk} --episode {episode}"
        )
    return lines


__all__ = ["run_cut_speed"]
