"""Take the video model's own music out of delivered HappyWan episodes, with no new takes (16 Dec 2026).

The server (fictora-drama ``POST /v1/spines/{id}/episodes/{n}/remove-model-music``) decides everything:
which cut plays, which takes it keeps, the music the episode's music card asks for, and the quote. This
module only asks for the quote, prints it, and starts it when the operator adds ``--confirm-spend``.
"""

from __future__ import annotations

import itertools
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from creation.harness.http_util import api_error_text, envelope_code


def _path(spine_id: str, episode: int) -> str:
    return f"/v1/spines/{spine_id}/episodes/{episode}/remove-model-music"


def _quote_line(episode: int, quote: Mapping[str, Any]) -> str:
    return (
        f"Episode {episode}: {quote.get('message')} "
        f"House cost about ${float(quote.get('house_usd') or 0):.2f}; the creator pays $0."
    )


def _one_episode(
    run: Any,
    spine_id: str,
    episode: int,
    *,
    confirm_spend: bool,
    asked: Mapping[str, str],
) -> tuple[str | None, bool]:
    """One episode's line (``None``: the story has no such episode), and whether the server could not answer."""

    status, quote = run.post_optional(_path(spine_id, episode), dict(asked))
    if status != 200 or not isinstance(quote, Mapping):
        if envelope_code(quote) == "episode_not_found":
            return None, True
        return f"Episode {episode}: not started. {api_error_text(quote)}", status >= 500
    line = _quote_line(episode, quote)
    if not confirm_spend:
        return line, False
    status, started = run.post_optional(
        _path(spine_id, episode),
        {**asked, "dry_run": False, "plan_id": quote.get("plan_id")},
    )
    if status not in (200, 202) or not isinstance(started, Mapping):
        return (
            f"{line}\n  Not started: {api_error_text(started)}. Nothing was spent.",
            False,
        )
    return (
        f"{line}\n  Started (run {started.get('job_id')}). The episode shows in the app once the server "
        "finishes it.",
        False,
    )


def run_remove_model_music(
    desk: Path,
    *,
    episodes: list[int] | None = None,
    all_episodes: bool = False,
    confirm_spend: bool = False,
    music: str | None = None,
    feeling: str | None = None,
    few_cues: bool = False,
    out: Any = None,
) -> str:
    """Quote, or with ``confirm_spend`` start, taking the model's music out of each named episode.

    Parameters
    ----------
    desk
        Series desk.
    episodes
        Episode ordinals.
    all_episodes
        Every episode of the story, from 1 until the server has no more.
    confirm_spend
        Start each quoted episode; without it nothing is started.
    music
        ``ours`` or ``none``, over each episode's music card; ``None`` keeps the card's answer.
    feeling
        Own words for our track; the server writes them to the episode's music answer when it starts.
    few_cues
        Our track as a few short cues with silence between, written the same way.
    out
        Text stream.

    Returns
    -------
    str
        The printed lines.

    Raises
    ------
    CommandStopped
        When no episode is named, or one is below 1.
    """

    from creation import episode_commands
    from creation.episode_commands import CommandStopped

    out = out or sys.stdout
    wanted = sorted(set(episodes or ()))
    if not wanted and not all_episodes:
        raise CommandStopped("name an episode with --episode N, or use --all")
    if any(episode < 1 for episode in wanted):
        raise CommandStopped("--episode is 1 or more")
    asked = {
        key: value
        for key, value in (
            ("music", music),
            ("feeling", feeling),
            ("cue_density", "few" if few_cues else None),
        )
        if value is not None
    }
    desk, state, run = episode_commands._desk_session(desk)
    spine_id = state.spine_id or ""
    lines: list[str] = []
    try:
        for episode in itertools.count(1) if all_episodes else wanted:
            line, stop = _one_episode(
                run, spine_id, episode, confirm_spend=confirm_spend, asked=asked
            )
            if line is None and all_episodes:
                break
            lines.append(line or f"Episode {episode}: the story has no such episode.")
            if stop and all_episodes:
                break
    finally:
        run.client.close()
    if not confirm_spend:
        lines.append(
            "Nothing was started. Run the same command with --confirm-spend to take the music out."
        )
    text = "\n".join(lines)
    print(text, file=out)
    return text


__all__ = ["run_remove_model_music"]
