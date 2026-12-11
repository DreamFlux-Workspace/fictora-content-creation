"""The story at a glance, printed from the server's ``story-glance`` route."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any, TextIO

DEFAULT_HEADINGS = {
    "story": "YOUR STORY",
    "land": "THIS EPISODE HAS TO LAND",
    "expect": "WHAT TO EXPECT",
}
MARKS = {"done": "✓", "now": "▶", "later": "·", "planned": "·"}


def fetch_glance(run: Any, spine_id: str, episode: int) -> dict[str, Any] | None:
    """Read the glance for ``episode``; ``None`` when the server cannot give it."""

    try:
        status, body = run.get_optional(f"/v1/spines/{spine_id}/story-glance?episode={episode}")
    except Exception:
        return None
    if not 200 <= status < 300 or not isinstance(body, dict):
        return None
    return body


def _number(value: Any) -> str:
    return str(int(value)) if isinstance(value, (int, float)) and float(value).is_integer() else str(value)


def _episode_range(ordinals: list[int]) -> str:
    low, high = min(ordinals), max(ordinals)
    return f"Ep {low}" if low == high else f"Ep {low}–{high}"


def glance_lines(glance: Mapping[str, Any]) -> list[str]:
    """Return the printed block as lines."""

    words = glance.get("words") if isinstance(glance.get("words"), Mapping) else {}

    def heading(key: str) -> str:
        return str(words.get(f"{key}_heading") or DEFAULT_HEADINGS[key])

    count, seconds, minutes = (
        glance.get("planned_episode_count"),
        glance.get("episode_seconds"),
        glance.get("total_minutes"),
    )
    lines = [
        f"{heading('story')} · {_number(count)} episodes × {_number(seconds)} s · about {_number(minutes)} min"
    ]
    if glance.get("logline"):
        lines.append(str(glance["logline"]))
    for part in glance.get("parts") or []:
        mark = MARKS.get(part.get("state"), "·")
        span = f"Ep {part.get('first_episode')}–{part.get('last_episode')}"
        lines.append(f"{mark} {part.get('title')}  {part.get('name')}  ({span})  {part.get('line')}")
    made = [row for row in glance.get("made_episodes") or [] if isinstance(row.get("ordinal"), int)]
    if made:
        lines.append(f"✓ {_episode_range([row['ordinal'] for row in made])} made")
    for row in glance.get("next_episodes") or []:
        lines.append(f"{MARKS.get(row.get('state'), '·')} Ep {row.get('ordinal')}  {row.get('line')}")
    brief = glance.get("episode_brief")
    if isinstance(brief, Mapping):
        lines += ["", heading("land"), str(brief.get("must_land") or "")]
        expect = [f"{label}: {brief[key]}" for key, label in (("before", "Before"), ("after", "After")) if brief.get(key)]
        if expect:
            lines += ["", heading("expect"), *expect]
    return lines


def print_story_glance(
    run: Any, spine_id: str | None, episode: int, *, out: TextIO | None = None
) -> bool:
    """Print the glance for ``episode``; say nothing and return ``False`` when it cannot be read."""

    if not spine_id:
        return False
    glance = fetch_glance(run, spine_id, episode)
    if glance is None:
        return False
    try:
        lines = glance_lines(glance)
    except (AttributeError, TypeError):
        return False
    print("\n".join(lines) + "\n", file=out or sys.stderr)
    return True
