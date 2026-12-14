"""Story objects the brief lists but the story has no record of: see them, add the ones the human names."""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from creation.episode_commands import CommandStopped, _desk_session
from creation.harness.http_util import api_error_text
from creation.prop_commands import _error_code

_OUTCOME_WORDS = {
    "added": "added",
    "already_recorded": "already on the story (nothing changed)",
    "not_listed": "not in the brief's missing list (check the spelling against `props --missing`)",
}


def _refused(status: int, answer: Any, desk: Path, *, what: str) -> CommandStopped:
    code = _error_code(answer)
    if status == 403:
        return CommandStopped(
            f"{what} is for operators only; this desk's session is a creator session. Nothing changed."
        )
    if status == 404 and code == "spine_not_found":
        return CommandStopped(
            "the server has no such story for this desk's session (it does not exist, or the session is not "
            "its owner or a member). Nothing changed."
        )
    if status in (404, 405):
        return CommandStopped(
            f"{what} needs the server update (this server has no story-objects route). Nothing changed."
        )
    if status == 409 and code == "spine_version_conflict":
        return CommandStopped(
            f"the story changed meanwhile. Nothing changed; see `fictora-produce props --desk {desk} --missing` again."
        )
    return CommandStopped(
        f"the server refused {what}: HTTP {status} {api_error_text(answer)}. Nothing changed."
    )


def run_missing_props(desk: Path, *, out: Any = None) -> list[Mapping[str, Any]]:
    """Print the story objects the brief lists with no record yet. Free, read-only, adds nothing.

    Parameters
    ----------
    desk
        Series desk.
    out
        Text stream.

    Returns
    -------
    list[Mapping[str, Any]]
        The server's objects, in the brief's order.

    Raises
    ------
    CommandStopped
        The server's refusal (operator-only, unknown story, an older server).
    """

    out = out or sys.stdout
    desk, state, run = _desk_session(desk)
    try:
        status, answer = run.get_optional(
            f"/v1/spines/{state.spine_id}/story-objects/missing"
        )
    finally:
        run.client.close()
    if status != 200 or not isinstance(answer, Mapping):
        raise _refused(status, answer, desk, what="listing missing story objects")
    objects = list(answer.get("objects") or [])
    if not objects:
        print(
            "Every object the brief lists is on the story already (kept or removed). Nothing to add.",
            file=out,
        )
        return objects
    print(
        f"{len(objects)} story object(s) the brief lists with no record yet (free, nothing added):",
        file=out,
    )
    for item in objects:
        first = item.get("first_episode_ordinal")
        print(
            f"  {item.get('name')}  first ep: {first if first is not None else 'on no board yet'}  "
            f"boards naming it: {item.get('boards_naming', 0)}  "
            f"lines a picture reaches: {item.get('lines_reaching_picture', 0)}",
            file=out,
        )
        if item.get("look"):
            print(f"    look: {item['look']}", file=out)
    print(
        f'Add the ones the human names: fictora-produce props --desk {desk} --add "NAME" ["NAME" ...] '
        "(free; draws nothing).",
        file=out,
    )
    return objects


def run_add_props(
    desk: Path, names: Sequence[str], *, out: Any = None
) -> Mapping[str, Any]:
    """Record the named story objects on the story. Free; draws and spends nothing.

    Parameters
    ----------
    desk
        Series desk.
    names
        Exact names from ``props --missing`` (any case).
    out
        Text stream.

    Returns
    -------
    Mapping[str, Any]
        The server's answer: per-name ``results``, ``pictures_owed``, ``draw_cost_usd`` (the total) and ``sheets``
        (left out by an older server).

    Raises
    ------
    CommandStopped
        The server's refusal (operator-only, unknown story, a stale story, an older server, a bad list).
    """

    out = out or sys.stdout
    desk, state, run = _desk_session(desk)
    digest = hashlib.sha256(
        "\n".join(name.casefold() for name in names).encode()
    ).hexdigest()[:12]
    try:
        status, answer = run.post_optional(
            f"/v1/spines/{state.spine_id}/story-objects/add",
            {"names": list(names)},
            idempotency_key=f"{state.idempotency_prefix}-props-add-{digest}",
        )
    finally:
        run.client.close()
    if not 200 <= status < 300 or not isinstance(answer, Mapping):
        raise _refused(status, answer, desk, what="adding story objects")
    for result in answer.get("results") or []:
        outcome = str(result.get("outcome"))
        prop_id = f" ({result['prop_id']})" if result.get("prop_id") else ""
        print(
            f"  {result.get('name')}{prop_id}: {_OUTCOME_WORDS.get(outcome, outcome)}",
            file=out,
        )
    cost = answer.get("draw_cost_usd")
    sheets = answer.get("sheets")
    shared = (
        f"; {sheets} sheet(s) draw several of them as one picture"
        if isinstance(sheets, int) and sheets > 0
        else ""
    )
    price = (
        f" (drawing them costs about ${float(cost):.2f} in all{shared})"
        if isinstance(cost, (int, float))
        else ""
    )
    print(
        f"{answer.get('added_pictures_owed', 0)} new object picture(s) owed; {answer.get('pictures_owed', 0)} owed "
        f"in the story now{price}. Nothing was drawn or paid: the next Boards or Look run draws them.",
        file=out,
    )
    return answer


__all__ = ["run_add_props", "run_missing_props"]
