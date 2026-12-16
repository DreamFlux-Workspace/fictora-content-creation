"""`calendar`: set a show's date cards on the story. One server call, free, nothing redrawn or refilmed.

The server owns the rules (fictora-drama, story PATCH): the start date is an ISO date, a gap is 0 or more
days, a story day is 1 to 31, and a beat must exist. These fields are read only when a show is finished,
so the server takes them at any phase with no cascade. The kit turns flags into the PATCH and prints what
comes back; it decides nothing and keeps nothing.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from creation import episode_commands as ec
from creation.orchestrate import save_spine_snapshot
from creation.spine_view import episode_id_for

ON_OFF = ("on", "off")


def _pairs(
    values: Sequence[str], flag: str, *, name_is_number: bool = False
) -> list[tuple[str, int]]:
    pairs: list[tuple[str, int]] = []
    for value in values:
        key, _, number = (part.strip() for part in value.partition("="))
        if not key or not number.isdigit() or (name_is_number and not key.isdigit()):
            raise ec.CommandStopped(
                f"{flag} {value!r}: write it as {'EPISODE_NUMBER' if name_is_number else 'BEAT_ID'}=NUMBER"
            )
        if any(key == earlier for earlier, _ in pairs):
            raise ec.CommandStopped(f"{flag} names {key} twice; send one value each")
        pairs.append((key, int(number)))
    return pairs


def calendar_patch(
    spine: Mapping[str, Any],
    *,
    start_date: str | None,
    time_cards: str | None,
    episode_numbers: str | None,
    gaps: Sequence[str],
    days: Sequence[str],
) -> dict[str, Any]:
    """The story PATCH body for the given flags; the server checks every value."""

    patch: dict[str, Any] = {}
    if start_date is not None:
        patch["story_start_date"] = start_date
    if time_cards is not None:
        patch["time_cards"] = time_cards == "on"
    if episode_numbers is not None:
        patch["episode_numbers_on_screen"] = episode_numbers == "on"
    if gaps:
        pairs = _pairs(gaps, "--gap", name_is_number=True)
        if any(int(ordinal) == 1 for ordinal, _ in pairs):
            raise ec.CommandStopped("--gap 1=N: episode 1 has no previous episode")
        patch["episodes"] = [
            {
                "episode_id": episode_id_for(spine, int(ordinal)),
                "days_after_previous": gap,
            }
            for ordinal, gap in pairs
        ]
    if days:
        patch["beats"] = [
            {"beat_id": beat, "story_day": day} for beat, day in _pairs(days, "--day")
        ]
    if not patch:
        raise ec.CommandStopped(
            "nothing to set: pass --start-date, --time-cards, --episode-numbers, --gap or --day"
        )
    return patch


def run_calendar(
    desk: Path,
    *,
    start_date: str | None = None,
    time_cards: str | None = None,
    episode_numbers: str | None = None,
    gaps: Sequence[str] = (),
    days: Sequence[str] = (),
    out: Any = None,
) -> Path:
    """Set the show's date cards on the server and save the story. Spends nothing.

    Parameters
    ----------
    desk
        Series desk with a story.
    start_date
        The day episode 1 opens on (``YYYY-MM-DD``).
    time_cards
        ``on`` shows a date card at each day change when finished; ``off`` turns them off.
    episode_numbers
        ``off`` removes the on-screen episode numbers; ``on`` shows them.
    gaps
        ``EPISODE=DAYS``: days from the previous episode's last day to this one's first.
    days
        ``BEAT_ID=DAY``: the story day inside its episode the beat starts.
    out
        Text stream.

    Returns
    -------
    Path
        The refreshed ``api/spine.json``.

    Raises
    ------
    CommandStopped
        No flag given, or a server refusal. Nothing changed.
    """

    out = out or sys.stdout
    desk, state, run = ec._desk_session(desk)
    try:
        spine = run.spine(state.spine_id or "")
        patch = calendar_patch(
            spine,
            start_date=start_date,
            time_cards=time_cards,
            episode_numbers=episode_numbers,
            gaps=gaps,
            days=days,
        )
        try:
            fresh = run.patch(
                f"/v1/spines/{state.spine_id}",
                {"spine_version": spine["spine_version"], "patch": patch},
            )
        except SystemExit as exc:
            code = exc.code
            raise ec.CommandStopped(
                code if isinstance(code, str) else ec.api_error_text(code)
            ) from None
    finally:
        run.client.close()
    path = save_spine_snapshot(desk, state.episode_ordinal, fresh)
    print(
        "Date cards saved on the story. Nothing is drawn, voiced or filmed again.",
        file=out,
    )
    for key, value in patch.items():
        print(f"  {key}: {value}", file=out)
    ec._note(desk, state.episode_ordinal, f"calendar: {sorted(patch)}")
    return path
