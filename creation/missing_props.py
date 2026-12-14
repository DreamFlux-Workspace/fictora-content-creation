"""Story objects the brief lists: see the missing and late ones, add or back-date them, and draw the pictures owed.

The server owns the list, the records and the price (``/story-objects/*``); the
kit sends the operator's words and prints the answers.
"""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from creation.episode_commands import (
    CommandStopped,
    _desk_session,
    _hold_for_look,
    _hold_for_pitch,
    _note,
)
from creation.harness.http_util import api_error_text
from creation.ops.floor import record_spend
from creation.prices import STILL_USD
from creation.production_state import load_production, save_production
from creation.prop_commands import _error_code, _save_pictures, draw_owed_pictures
from creation.story_objects import owed_digest, owed_pictures

#: The most ``draw-props --confirm-spend`` spends on one batch unless ``--max-usd`` says more.
DRAW_PROPS_MAX_USD = 1.00

_BACKDATE_WORDS = {
    "already_first": "already starts on the first episode whose boards name it (nothing changed)",
    "not_recorded": "has no record on the story (add it first with `props --add`)",
    "not_listed": "is not an object the brief lists (check the spelling against `props --missing`)",
    "place": "is a place, not an object (nothing changed)",
}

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
    else:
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
    late = list(answer.get("late_records") or [])
    if late:
        print(
            f"{len(late)} object record(s) start later than the boards that show them (free to fix):",
            file=out,
        )
        for record in late:
            name = record.get("name")
            print(
                f"  {name}: recorded from episode {record.get('recorded_from')} but first on episode "
                f"{record.get('first_named_on')}'s boards ({record.get('boards_naming', 0)} boards): "
                f'back-date it with props --backdate "{name}"',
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
        The server's answer: per-name ``results``, ``pictures_owed`` and ``draw_cost_usd``.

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
    price = (
        f" (an object picture is about ${float(cost):.2f})"
        if isinstance(cost, (int, float))
        else ""
    )
    print(
        f"{answer.get('added_pictures_owed', 0)} new object picture(s) owed; {answer.get('pictures_owed', 0)} owed "
        f"in the story now{price}. Nothing was drawn or paid: the next Boards or Look run draws them.",
        file=out,
    )
    return answer


def run_backdate_props(
    desk: Path, names: Sequence[str], *, out: Any = None
) -> Mapping[str, Any]:
    """Move each named late record's first episode back to the first boards that show it. Free; draws nothing.

    Parameters
    ----------
    desk
        Series desk.
    names
        Exact names from the ``late_records`` of ``props --missing`` (any case).
    out
        Text stream.

    Returns
    -------
    Mapping[str, Any]
        The server's answer: per-name ``results``.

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
            f"/v1/spines/{state.spine_id}/story-objects/backdate",
            {"names": list(names)},
            idempotency_key=f"{state.idempotency_prefix}-props-backdate-{digest}",
        )
    finally:
        run.client.close()
    if not 200 <= status < 300 or not isinstance(answer, Mapping):
        raise _refused(status, answer, desk, what="back-dating story objects")
    for result in answer.get("results") or []:
        outcome = str(result.get("outcome"))
        prop_id = f" ({result['prop_id']})" if result.get("prop_id") else ""
        if outcome == "backdated":
            said = (
                f"backdated: now from episode {result.get('now_from')} "
                f"(was {result.get('recorded_from')})"
            )
        else:
            said = _BACKDATE_WORDS.get(outcome, outcome)
        print(f"  {result.get('name')}{prop_id}: {said}", file=out)
    print("Free; nothing was drawn or paid.", file=out)
    return answer


def _usd(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _why_no_yes(
    *,
    owed: int,
    usd: float | None,
    cost: Any,
    max_usd: float,
    cast_owed: list[tuple[str, str]],
) -> str | None:
    """Why a yes cannot draw this batch, or ``None``: a missing or too-high server price, or cast owed too."""

    if usd is None:
        return (
            f"the server said {owed} object picture(s) are owed but gave no price for them "
            f"(draw_cost_usd: {cost!r}), so a yes would not be a yes to a known price"
        )
    if usd > max_usd + 1e-9:
        return (
            f"the server's price for {owed} object picture(s) is ${usd:.2f}, over the ${max_usd:.2f} cap. "
            "If the human said yes to that price knowingly, run again with --max-usd set to at least it"
        )
    if cast_owed:
        names = ", ".join(name for _, name in cast_owed)
        return (
            f"the story also owes {len(cast_owed)} cast picture(s) ({names}). One picture job draws those "
            "too, and the server's price covers object pictures only. Draw the cast first (`step` at the "
            "plates, or redraw-plate), then run draw-props again"
        )
    return None


def run_draw_props(
    desk: Path,
    *,
    confirm_spend: bool = False,
    max_usd: float = DRAW_PROPS_MAX_USD,
    out: Any = None,
) -> list[Path]:
    """Draw every object picture the story owes, in one picture job. Prices first; draws only with the yes.

    The price is the server's (``GET /story-objects/missing``: ``pictures_owed``
    and ``draw_cost_usd``). The first run prints it and sends nothing. With
    ``--confirm-spend`` the price is read and printed again, and nothing is sent
    when it is missing, over ``max_usd``, not the one shown, or when cast
    pictures are owed too. Then one ``cast/enrol`` job draws what the story owes
    (:func:`creation.prop_commands.draw_owed_pictures`) under the key
    ``<desk prefix>-props-owed-<hash of the owed prop ids>-aN``: a rerun after a
    cut-off picks up the same job. Object pictures are story-wide, so this runs
    whatever episode the desk is on; the episode only names the files. The
    desk's phase is never changed.

    Parameters
    ----------
    desk
        Series desk.
    confirm_spend
        The human said yes to the price the first run printed.
    max_usd
        The most this batch may cost; a higher server price is refused.
    out
        Text stream.

    Returns
    -------
    list[Path]
        The new pictures, empty when nothing was drawn.

    Raises
    ------
    CommandStopped
        The server's refusal, a yes that cannot be honoured, or a job that drew no new object picture.
    """

    out = out or sys.stdout
    _hold_for_pitch(desk, "draw-props")
    _hold_for_look(desk, "draw-props")
    desk, state, run = _desk_session(desk)
    ep = state.episode_ordinal
    command = f"fictora-produce draw-props --desk {desk}"
    try:
        status, report = run.get_optional(
            f"/v1/spines/{state.spine_id}/story-objects/missing"
        )
        if status != 200 or not isinstance(report, Mapping):
            raise _refused(
                status, report, desk, what="reading the object pictures owed"
            )
        owed = report.get("pictures_owed")
        if isinstance(owed, bool) or not isinstance(owed, int) or owed <= 0:
            print(
                "No object pictures are owed on this story. Nothing was drawn or paid.",
                file=out,
            )
            return []
        cost = report.get("draw_cost_usd")
        usd = _usd(cost)
        spine = run.spine(state.spine_id or "")
        cast_owed, props_owed = owed_pictures(spine)
        unit = f"props-owed-{owed_digest([pid for pid, _ in props_owed])}"
        price = (
            f"{owed} object picture(s) owed; drawing them costs about ${usd:.2f} in all."
            if usd is not None
            else f"{owed} object picture(s) owed; the server gave no price."
        )
        print(price, file=out)
        if props_owed:
            print(f"  Objects: {', '.join(name for _, name in props_owed)}", file=out)
        blocker = _why_no_yes(
            owed=owed, usd=usd, cost=cost, max_usd=max_usd, cast_owed=cast_owed
        )
        production = load_production(desk)
        shown = production.drawing_estimates.get(unit)
        if not confirm_spend:
            if blocker:
                print(
                    f"Nothing was drawn. A yes cannot draw this yet: {blocker}.",
                    file=out,
                )
                return []
            production.drawing_estimates[unit] = float(usd or 0.0)
            save_production(desk, production)
            print(
                "Nothing was drawn. Run again with --confirm-spend to draw.\n"
                f"Human yes, then `{command} --confirm-spend`.",
                file=out,
            )
            return []
        if blocker is None and shown is None:
            blocker = "no price was shown for these objects on this desk"
        elif blocker is None and usd is not None and abs(shown - usd) > 0.001:
            blocker = (
                f"the price changed from ${shown:.2f} to ${usd:.2f} since it was shown"
            )
        if blocker:
            raise CommandStopped(
                f"draw-props --confirm-spend did NOT draw: {blocker}. Nothing was sent or charged. "
                f"Show the price to the human, then run `{command}` again on its own line."
            )
        print(
            f"Drawing with the human's yes: {owed} object picture(s), ${usd:.2f}.",
            file=out,
        )
        spine, drawn_props, drawn_cast = draw_owed_pictures(
            desk,
            run,
            spine,
            unit=unit,
            what="the owed object pictures",
            terminal_name=f"{unit}-terminal",
        )
        if not drawn_props:
            raise CommandStopped(
                "the picture job finished but no object has a new picture on the story (the server may have "
                "handed back an earlier job). Nothing was booked; check `fictora-produce props` and tell the "
                "Fictora team."
            )
        saved = _save_pictures(desk, spine, ep=ep, props=drawn_props, cast=drawn_cast)
    finally:
        run.client.close()
    each = float(usd or 0.0) / owed
    for pid, _ in drawn_props:
        record_spend(desk, episode=ep, usd=each, unit=f"object-picture:{pid}")
    for cid, _ in drawn_cast:
        record_spend(desk, episode=ep, usd=float(STILL_USD), unit=f"plate-owed:{cid}")
    production = load_production(desk)
    production.drawing_estimates.pop(unit, None)
    save_production(desk, production)
    booked = each * len(drawn_props) + float(STILL_USD) * len(drawn_cast)
    names = ", ".join(name for _, name in drawn_props)
    _note(
        desk,
        ep,
        f"owed object pictures drawn: {names}; {len(drawn_props)} picture(s), ${booked:.2f}.",
    )
    paths = list(saved.values())
    for path in paths:
        print(str(path), file=out)
    print(
        f"{len(drawn_props)} object picture(s) drawn (${booked:.2f}); the desk's step is where it was.",
        file=out,
    )
    again = "" if production.phase == "wait_plates" else " --again"
    print(
        "Show the new pictures to the human; one yes covers the cast and objects: "
        f"fictora-produce approve --desk {desk} --gate plates{again} ($0, draws nothing). "
        "Until then boards are drawn without these pictures.",
        file=out,
    )
    return paths


__all__ = [
    "DRAW_PROPS_MAX_USD",
    "run_add_props",
    "run_backdate_props",
    "run_draw_props",
    "run_missing_props",
]
