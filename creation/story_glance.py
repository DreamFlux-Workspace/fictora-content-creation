from __future__ import annotations

import logging
import sys
from collections.abc import Mapping
from typing import Any

LOG = logging.getLogger(__name__)
READ_TIMEOUT_SECONDS = 8.0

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


def _fill(words: Mapping[str, Any], key: str, **holes: Any) -> str:
    template = words.get(key)
    if not isinstance(template, str) or not template:
        return ""
    try:
        return template.format(**holes)
    except (KeyError, IndexError, ValueError):
        return ""


def _span(words: Mapping[str, Any], first: Any, last: Any) -> str | None:
    low, high = _number(first), _number(last)
    if low is None or high is None:
        return None
    if low == high:
        return _fill(words, "episode_short", n=low) or None
    return _fill(words, "episode_range", first=low, last=high) or None


def glance_lines(glance: Mapping[str, Any]) -> list[str]:
    """Return the printed block as lines, in the server's words."""

    words = glance.get("words") if isinstance(glance.get("words"), Mapping) else {}

    def word(key: str) -> str:
        value = words.get(key)
        return value if isinstance(value, str) else ""

    lines = []
    story = " · ".join(bit for bit in (word("story_heading"), word("summary")) if bit)
    if story:
        lines.append(story)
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
        made_line = _fill(words, "made_line", first=min(made), last=max(made))
        if made_line:
            lines.append(f"✓ {made_line}")
    for row in glance.get("next_episodes") or []:
        short = _span(words, row.get("ordinal"), row.get("ordinal"))
        if short:
            lines.append(
                f"{MARKS.get(row.get('state'), '·')} {short}  {row.get('line') or ''}".rstrip()
            )
    brief = glance.get("episode_brief")
    if isinstance(brief, Mapping):
        land = [
            bit
            for bit in (word("land_heading"), str(brief.get("must_land") or ""))
            if bit
        ]
        if land:
            lines += ["", *land]
        expect = [
            f"{word(label_key)}: {brief[key]}"
            for key, label_key in (
                ("before", "before_label"),
                ("after", "after_label"),
            )
            if brief.get(key) and word(label_key)
        ]
        if expect:
            lines += [
                "",
                *([word("expect_heading")] if word("expect_heading") else []),
                *expect,
            ]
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
