from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from typing import Any

LOG = logging.getLogger(__name__)
READ_TIMEOUT_SECONDS = 8.0

DEFAULT_HEADINGS = {
    "story": "YOUR STORY",
    "land": "THIS EPISODE HAS TO LAND",
    "expect": "WHAT TO EXPECT",
}
MARKS = {"done": "✓", "now": "▶", "later": "·", "planned": "·"}
_last_printed: list[str] = []


def fetch_glance(run: Any, spine_id: str, episode: int) -> dict[str, Any] | None:
    """Read the glance for ``episode``; ``None`` when the server cannot give it."""

    try:
        status, body = run.get_optional(
            f"/v1/spines/{spine_id}/story-glance?episode={episode}",
            attempts=1,
            timeout=READ_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        LOG.info("story glance not read: %s", exc)
        return None
    if not 200 <= status < 300 or not isinstance(body, dict):
        return None
    return body


def _number(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return str(int(value)) if float(value).is_integer() else str(value)


def _fill(words: Mapping[str, Any], key: str, fallback: str, **holes: Any) -> str:
    template = words.get(key)
    for text in (template, fallback):
        if isinstance(text, str) and text:
            try:
                return text.format(**holes)
            except (KeyError, IndexError, ValueError):
                continue
    return ""


def _span(words: Mapping[str, Any], first: Any, last: Any) -> str | None:
    low, high = _number(first), _number(last)
    if low is None or high is None:
        return None
    if low == high:
        return _fill(words, "episode_short", "Ep {n}", n=low)
    return _fill(words, "episode_range", "Ep {first}–{last}", first=low, last=high)


def _summary(glance: Mapping[str, Any], words: Mapping[str, Any]) -> str | None:
    if isinstance(words.get("summary"), str) and words["summary"]:
        return words["summary"]
    count, seconds, minutes = (
        _number(glance.get("planned_episode_count")),
        _number(glance.get("episode_seconds")),
        _number(glance.get("total_minutes")),
    )
    if count is None or seconds is None or minutes is None:
        return None
    return f"{count} episodes × {seconds} s · about {minutes} min"


def glance_lines(glance: Mapping[str, Any]) -> list[str]:
    """Return the printed block as lines, in the server's words."""

    words = glance.get("words") if isinstance(glance.get("words"), Mapping) else {}

    def heading(key: str) -> str:
        return str(words.get(f"{key}_heading") or DEFAULT_HEADINGS[key])

    summary = _summary(glance, words)
    lines = [f"{heading('story')} · {summary}" if summary else heading("story")]
    if glance.get("logline"):
        lines.append(str(glance["logline"]))
    for part in glance.get("parts") or []:
        state = part.get("state")
        span = _span(words, part.get("first_episode"), part.get("last_episode"))
        label = words.get(f"state_{state}")
        tail = " · ".join(str(bit) for bit in (span, label) if bit)
        pieces = [str(part.get("title") or ""), str(part.get("name") or "")]
        text = "  ".join(piece for piece in pieces if piece)
        if tail:
            text += f"  ({tail})"
        if part.get("line"):
            text += f"  {part['line']}"
        lines.append(f"{MARKS.get(state, '·')} {text}")
    made = [
        row["ordinal"]
        for row in glance.get("made_episodes") or []
        if isinstance(row.get("ordinal"), int)
    ]
    if made:
        lines.append(
            "✓ "
            + _fill(
                words,
                "made_line",
                "Ep {first}–{last} made",
                first=min(made),
                last=max(made),
            )
        )
    for row in glance.get("next_episodes") or []:
        short = _span(words, row.get("ordinal"), row.get("ordinal"))
        if short:
            lines.append(
                f"{MARKS.get(row.get('state'), '·')} {short}  {row.get('line') or ''}".rstrip()
            )
    brief = glance.get("episode_brief")
    if isinstance(brief, Mapping):
        lines += ["", heading("land"), str(brief.get("must_land") or "")]
        expect = [
            f"{words.get(label_key) or fallback}: {brief[key]}"
            for key, label_key, fallback in (
                ("before", "before_label", "Before"),
                ("after", "after_label", "After"),
            )
            if brief.get(key)
        ]
        if expect:
            lines += ["", heading("expect"), *expect]
    return lines


def print_story_glance(run: Any, spine_id: str | None, episode: int) -> bool:
    """Print the glance to stderr; say nothing and return ``False`` when it cannot be read or built.

    The same block twice in a row in one process is printed once.
    """

    if not spine_id:
        return False
    try:
        glance = fetch_glance(run, spine_id, episode)
        if glance is None:
            return False
        block = "\n".join(glance_lines(glance)) + "\n"
        if _last_printed[-1:] != [block]:
            print(block, file=sys.stderr)
            _last_printed[:] = [block]
    except Exception as exc:
        LOG.info("story glance not shown: %s", exc)
        return False
    return True
