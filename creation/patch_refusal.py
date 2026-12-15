"""Explain the server's ``invalid_patch`` refusal of a beat or frame edit.

The server names the field and the rule itself (``details.validation_errors``
``{loc, msg, type}`` and a message naming the fields) and names the frame-cast
rules (``frame_cast_mismatch``, ``frame_cast_needs_staging``,
``off_screen_cast_on_frame``, ``voice_only_cast_on_screen``,
``details.unknown_frame_cast_ids``); the kit prints those as they are. When a
refusal carries no field detail, the kit says what the request carried and which
fields the edit changed.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

#: The refusal code both routes answer for a request the contract refuses.
INVALID_PATCH = "invalid_patch"
#: Fields the server holds to a rule the edit can break, and the rule in the operator's words.
STRICT_FIELDS: dict[str, str] = {
    "reaction_kind": (
        "a kind from the deploy's expression library (`GET /v1/capabilities`), spelled as the kind, "
        "not the label; on a beat, use `--expression` instead of --set"
    ),
    "reaction_cast_id": (
        "needs a reaction_kind on the same frame, and must be a cast_id in that frame's subject_blocking"
    ),
    "subject_blocking": (
        "each entry needs cast_id, frame_position, pose, gaze and interaction (not blank); a cast_id once"
    ),
    "story_objects": "a list with at least one item, none blank",
    "palette": "a list with at least one item, none blank",
    "continuity_invariants": "a list with at least one item, none blank",
    "chain": "a list of one to six steps, none blank",
    "camera_move": "a camera move token the deploy lists",
    "camera": "an object {move, intensity, end_framing} on a beat's motion direction",
    "duration_seconds": "fixed by the server; it cannot be changed",
    "single_take": "fixed by the server; it cannot be changed",
}

#: Named frame-cast refusals (fictora-drama #498) and the edit that fixes each.
FRAME_CAST_FIXES: dict[str, str] = {
    "frame_cast_needs_staging": (
        "someone added to the shot needs staging: send subject_blocking with an entry for them "
        "(cast_id, frame_position, pose, gaze, interaction), e.g. --set 'subject_blocking=[{...}, {...}]'; "
        "cast_refs follows it"
    ),
    "frame_cast_mismatch": (
        "cast_refs and subject_blocking name different people: send only one of them (the other follows)"
    ),
    "off_screen_cast_on_frame": (
        "that character is only heard in this take: bring their line back on screen first "
        "(`line --line ID --on-screen`; if their beat forbids 'visible NAME', take that out of the beat's "
        "forbidden elements too, with `edit --beat`), or leave them out of the shot"
    ),
    "voice_only_cast_on_screen": (
        "a voice-only character is never drawn: leave them out of cast_refs and subject_blocking"
    ),
}
#: The spine rule an older server (before fictora-drama #498) breaks when a frame's cast changes one way.
OLD_CAST_RULE = "subject blocking must match cast_refs"
OLDER_CAST_FIX = (
    "this deploy is older than fictora-drama #498: change who is in the shot through subject_blocking "
    "(the kit sends cast_refs to match); cast_refs alone cannot remove someone there"
)


def changed_fields(changed: Sequence[str]) -> list[str]:
    """Field paths from the edit's change lines (``  visual_brief.cell_role: a  ->  b``).

    Parameters
    ----------
    changed
        Change lines as :func:`creation.episode_commands.build_patch` prints them.

    Returns
    -------
    list[str]
        ``cell_role``, ``subject_blocking.0.pose``, ... (the ``visual_brief.`` /
        ``motion_direction.`` prefix dropped), in order, once each.
    """

    found: list[str] = []
    for line in changed:
        match = re.match(r"\s*([A-Za-z0-9_.]+):\s", line)
        if not match:
            continue
        path = re.sub(r"^(visual_brief|motion_direction)\.", "", match.group(1))
        if path not in found:
            found.append(path)
    return found


def delivery_refusal(value: Any, values: Sequence[str]) -> str | None:
    """Say why a ``delivery`` value would be refused, or ``None`` when the server takes it.

    Parameters
    ----------
    value
        What ``--set delivery=…`` asked for (``None`` clears it and is always taken).
    values
        ``edit_limits.line_deliveries`` from the deploy's capabilities.

    Returns
    -------
    str | None
        The refusal, naming every value and the nearest one.
    """

    if value is None or str(value) in values:
        return None
    near = difflib.get_close_matches(
        str(value).strip().lower().replace(" ", "_"), list(values), n=1, cutoff=0.5
    )
    hint = f" (did you mean {near[0]!r}?)" if near else ""
    return (
        f"delivery {value!r} is not one the server takes{hint}. It takes: {', '.join(values)}; "
        "or null for a plain delivery (from this deploy's capabilities). Nothing was sent."
    )


def explain_invalid_patch(
    message: str,
    patch: Mapping[str, Any],
    changed: Sequence[str],
) -> str | None:
    """Say which fields a refused beat or frame edit carried, and which of them are likely at fault.

    Parameters
    ----------
    message
        The kit's refusal text (``HTTP 400: invalid_patch: The cascade preview edit is invalid.``).
    patch
        What was sent (``{"frames": [...]}`` or ``{"beats": [...]}``).
    changed
        The edit's change lines.

    Returns
    -------
    str | None
        The explanation to print under the refusal: the server's own rows when it named them
        (fictora-drama #498), a fix for a named frame-cast refusal, else the fields sent and the
        ones the edit changed. ``None`` when it is not a beat or frame refusal the kit explains.
    """

    if patch.get("frames"):
        entry, holder = patch["frames"][0], "visual_brief"
    elif patch.get("beats"):
        entry, holder = patch["beats"][0], "motion_direction"
    else:
        return None
    code = refusal_code(message)
    if code in FRAME_CAST_FIXES and patch.get("frames"):
        return f"  fix: {FRAME_CAST_FIXES[code]}"
    if code != INVALID_PATCH:
        return None
    fields = changed_fields(changed)
    sent = [key for key in (entry or {}) if key not in ("frame_id", "beat_id")]
    carried = (
        f"    {', '.join(sent) or '(nothing)'} on {entry.get('frame_id') or entry.get('beat_id')}"
        + (
            f" (the whole {holder} is sent; this edit changed: {', '.join(fields)})"
            if fields
            else ""
        )
    )
    named = server_named_rules(message)
    if named is not None:
        # fictora-drama #498 on: the server names the field and the rule; say it, never guess.
        lines = ["  the server named what is wrong:", *(f"    {row}" for row in named)]
        if any(OLD_CAST_RULE in row for row in named) or OLD_CAST_RULE in message:
            lines.append(f"  fix: {OLDER_CAST_FIX}")
        return "\n".join([*lines, "  what the request carried:", carried])
    return "\n".join(
        [
            "  the server gave no field detail for this refusal. What the request carried:",
            carried,
        ]
    )


def refusal_code(message: str) -> str:
    """The error code in the kit's ``HTTP 400: code: message (details {…})`` text, or ``""``."""

    found = re.search(r"HTTP \d+[^:]*: ([a-z][a-z0-9_]*): ", message)
    return found.group(1) if found else ""


def _details(message: str) -> dict[str, Any] | None:
    raw = re.search(r"\(details (\{.*\})\)", message)
    if not raw:
        return None
    try:
        parsed = json.loads(raw.group(1))
    except ValueError:
        return {"unreadable": True}
    return parsed if isinstance(parsed, dict) else None


def _row(row: Any) -> str:
    if isinstance(row, Mapping):
        loc = row.get("loc")
        where = (
            ".".join(str(part) for part in loc if part not in ("body", "query", "path"))
            if isinstance(loc, list)
            else str(loc or "")
        )
        text = str(row.get("msg") or row.get("message") or row)
        return f"{where}: {text}" if where else text
    return str(row)


def server_named_rules(message: str) -> list[str] | None:
    """What the server said was wrong with an ``invalid_patch``, or ``None`` when it said nothing.

    fictora-drama #498 fills ``details.validation_errors`` (``{loc, msg, type}``)
    and names the fields in the message; the spine contract has always listed
    ``details.violations``; ``details.unknown_frame_cast_ids`` names cast that
    is not in the story.

    Parameters
    ----------
    message
        The kit's refusal text.

    Returns
    -------
    list[str] | None
        One line per rule the server named; ``None`` for the bare fixed copy.
    """

    details = _details(message) or {}
    rows: list[str] = []
    for key in ("validation_errors", "violations"):
        rows += [_row(row) for row in details.get(key) or []]
    unknown = details.get("unknown_frame_cast_ids")
    if unknown:
        rows.append(f"not in the story's cast: {unknown}")
    if details.get("unreadable"):
        rows.append("(the details above were cut short; they are the server's words)")
    if not rows:
        after = re.search(r"is invalid: (.+?)(?: \(details |$)", message)
        if after:
            rows.append(after.group(1).strip())
    return rows or None
