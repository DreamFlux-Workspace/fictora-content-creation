"""Story objects the brief lists: see the missing and late ones, add or back-date them, and draw the pictures owed."""

from __future__ import annotations

import hashlib
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from creation.episode_commands import (
    RESTARTABLE_JOB_STATUSES,
    CommandStopped,
    _desk_session,
    _hold_for_look,
    _hold_for_pitch,
    _note,
)
from creation.harness.http_util import api_error_text
from creation.ops.floor import record_spend, take_job_booked
from creation.production_state import load_production, save_production
from creation.prop_commands import (
    StoryChanged,
    _error_code,
    _save_pictures,
    draw_owed_pictures,
)
from creation.story_objects import owed_digest, owed_pictures

DRAW_PROPS_MAX_USD = 1.00
_BATCH = "draw-props-batch"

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
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _names(items: Sequence[tuple[str, str]]) -> str:
    return ", ".join(name for _, name in items)


def _blocker(
    *,
    owed: int,
    usd: float | None,
    cost: Any,
    max_usd: float,
    cast_owed: list[tuple[str, str]],
    props_owed: list[tuple[str, str]],
    shown: float | None,
    confirm_spend: bool,
) -> str | None:
    """Why a yes cannot draw this batch now, or ``None`` when it may."""

    if usd is None:
        return (
            f"the server said {owed} object picture(s) are owed but gave no usable price for them "
            f"(draw_cost_usd: {cost!r}), so a yes would not be a yes to a known price"
        )
    if usd > max_usd + 1e-9:
        return (
            f"the server's price for {owed} object picture(s) is ${usd:.2f}, over the ${max_usd:.2f} cap. "
            "If the human said yes to that price knowingly, run again with --max-usd set to at least it"
        )
    if len(props_owed) != owed:
        listed = _names(props_owed) or "none"
        return (
            f"the server counts {owed} object picture(s) owed, but the story as read shows "
            f"{len(props_owed)} ({listed}), so the price may not match what one job draws. "
            "Tell the Fictora team"
        )
    if cast_owed:
        return (
            f"the story also owes {len(cast_owed)} cast picture(s) ({_names(cast_owed)}). One picture job "
            "draws those too, and the server's price covers object pictures only. Draw the cast first "
            "(`step` at the plates, or redraw-plate), then run draw-props again"
        )
    if not confirm_spend:
        return None
    if shown is None:
        return "no price was shown for these objects on this desk"
    if abs(shown - usd) > 0.001:
        return f"the price changed from ${shown:.2f} to ${usd:.2f} since it was shown"
    return None


def _picture_jobs(spine: Mapping[str, Any]) -> dict[str, str | None]:
    """Each object's newest picture: the server job that drew it (``source_job_id``), by prop id."""

    jobs: dict[str, str | None] = {}
    for asset in spine.get("media_assets") or []:
        if (
            isinstance(asset, Mapping)
            and asset.get("relation_type") == "prop"
            and asset.get("kind", "still") == "still"
        ):
            job = asset.get("source_job_id")
            jobs[str(asset.get("relation_id"))] = str(job) if job else None
    return jobs


def _valid_batch(raw: Any) -> dict[str, Any] | None:
    """The batch record, or ``None`` when it is not one this kit wrote."""

    if not isinstance(raw, Mapping):
        return None
    props = raw.get("props")
    usd, owed = _usd(raw.get("usd")), raw.get("owed")
    if (
        not isinstance(raw.get("unit"), str)
        or not isinstance(raw.get("spine_id"), str)
        or not isinstance(props, list)
        or not all(isinstance(p, (list, tuple)) and len(p) == 2 for p in props)
        or usd is None
        or isinstance(owed, bool)
        or not isinstance(owed, int)
        or owed <= 0
        or not isinstance(raw.get("before"), Mapping)
        or not isinstance(raw.get("attempts"), Mapping)
    ):
        return None
    return dict(raw)


def _drop_batch(desk: Path, unit: str | None = None) -> None:
    production = load_production(desk)
    production.pending.pop(_BATCH, None)
    if unit:
        production.drawing_estimates.pop(unit, None)
    save_production(desk, production)


def _another_job_ran(desk: Path, batch: Mapping[str, Any]) -> bool:
    """Whether a picture job other than the batch's finished on this desk since the yes."""

    attempts = load_production(desk).attempts
    return any(
        count > int(batch["attempts"].get(unit, 0))
        for unit, count in attempts.items()
        if unit != batch["unit"]
    )


def _finish_batch(
    desk: Path, run: Any, ep: int, batch: Mapping[str, Any], out: Any
) -> list[Path]:
    """Save and book the pictures this batch's job drew, then clear the batch; the rest stays owed.

    A picture counts as this job's when its ``source_job_id`` changed since the
    yes and no other picture job finished on the desk meanwhile; anything else
    is named and not booked. Each booking carries the picture's job id, so a
    rerun after a crash mid-booking never books one twice.
    """

    spine = run.spine(str(batch["spine_id"]))
    _, still = owed_pictures(spine)
    still_ids = {pid for pid, _ in still}
    jobs = _picture_jobs(spine)
    shared = _another_job_ran(desk, batch)
    drawn: list[tuple[str, str, str]] = []
    left: list[tuple[str, str]] = []
    elsewhere: list[tuple[str, str]] = []
    for pid, name in ((str(p), str(n)) for p, n in batch["props"]):
        job = jobs.get(pid)
        if pid in still_ids:
            left.append((pid, name))
        elif job and job != batch["before"].get(pid) and not shared:
            drawn.append((pid, name, job))
        else:
            elsewhere.append((pid, name))
    pairs = [(pid, name) for pid, name, _ in drawn]
    saved = _save_pictures(desk, spine, ep=ep, props=pairs, cast=[]) if drawn else {}
    each = float(batch["usd"]) / int(batch["owed"])
    for pid, _, job in drawn:
        if not take_job_booked(desk, job):
            record_spend(
                desk, episode=ep, usd=each, unit=f"object-picture:{pid}", job_id=job
            )
    _drop_batch(desk, str(batch["unit"]))
    if elsewhere:
        print(
            f"{_names(elsewhere)}: drawn, but not provably by this job (another picture run finished on this "
            "desk meanwhile, or the story does not say which job drew it). Not booked here.",
            file=out,
        )
    if not drawn:
        raise CommandStopped(
            "no object has a new picture from this job (it failed, never started, or another run drew them). "
            "Nothing was booked; run draw-props again for a fresh price if any are still owed."
        )
    booked = each * len(drawn)
    _note(
        desk,
        ep,
        f"owed object pictures drawn: {_names(pairs)}; {len(drawn)} picture(s), ${booked:.2f}.",
    )
    for pid, name in pairs:
        if pid in saved:
            print(str(saved[pid]), file=out)
        else:
            print(
                f"!! {name} ({pid}) was drawn but its picture could not be saved on the desk; "
                "see `fictora-produce props`.",
                file=out,
            )
    print(
        f"{len(drawn)} object picture(s) drawn (${booked:.2f}); the desk's step is where it was.",
        file=out,
    )
    if left:
        print(
            f"{len(left)} object picture(s) are still owed ({_names(left)}); run draw-props again for their price.",
            file=out,
        )
    again = "" if load_production(desk).phase == "wait_plates" else " --again"
    print(
        "Show the new pictures to the human; one yes covers the cast and objects: "
        f"fictora-produce approve --desk {desk} --gate plates{again} ($0, draws nothing). "
        "Until then boards are drawn without these pictures.",
        file=out,
    )
    return list(saved.values())


def _run_batch_job(
    desk: Path, run: Any, batch: Mapping[str, Any], spine: Mapping[str, Any], out: Any
) -> None:
    """Run (or pick up) the batch's job; a changed story or a job that ended failed clears the batch."""

    unit = str(batch["unit"])
    try:
        draw_owed_pictures(
            desk, run, spine, unit=unit, terminal_name=f"{unit}-terminal"
        )
    except StoryChanged:
        _drop_batch(desk, unit)
        raise
    except CommandStopped:
        if unit not in load_production(desk).pending:
            _drop_batch(desk, unit)
            print(
                "The picture job ended without finishing, and draw-props booked nothing from it; "
                "the next draw-props asks for a fresh price.",
                file=out,
            )
        raise


def _saved_job_status(run: Any, pending: Mapping[str, Any]) -> str | None:
    """The saved picture job's status on the server, or ``None`` when there is no saved job or no answer."""

    job_id = pending.get("job_id")
    if not job_id:
        return None
    code, payload = run.get_optional(
        f"/v1/video-generations/{quote(str(job_id), safe='')}"
    )
    if code != 200 or not isinstance(payload, Mapping):
        return None
    status = payload.get("status")
    return str(status) if status else None


def _resume_batch(
    desk: Path, run: Any, ep: int, raw: Any, spine_id: str, out: Any
) -> list[Path] | None:
    """Finish an earlier yes's batch, or drop a batch that cannot be finished (``None``: price afresh)."""

    batch = _valid_batch(raw)
    if batch is None:
        _drop_batch(desk)
        print(
            "An earlier draw-props record on this desk could not be read, so it was dropped. Nothing was "
            "booked from it.",
            file=out,
        )
        return None
    if batch["spine_id"] != spine_id:
        _drop_batch(desk, str(batch["unit"]))
        print(
            f"An earlier draw-props yes was for another story ({batch['spine_id']}); this desk is now on "
            f"{spine_id}. It was dropped and nothing was booked from it.",
            file=out,
        )
        return None
    unit = str(batch["unit"])
    print(
        f"Picking up the object pictures the human already said yes to ({len(batch['props'])} picture(s), "
        f"${float(batch['usd']):.2f}); no second charge.",
        file=out,
    )
    pending = load_production(desk).pending.get(unit)
    if pending is not None:
        status = _saved_job_status(run, pending)
        if status in RESTARTABLE_JOB_STATUSES:
            production = load_production(desk)
            production.pending.pop(unit, None)
            production.attempts[unit] = production.attempts.get(unit, 0) + 1
            save_production(desk, production)
            _drop_batch(desk, unit)
            raise CommandStopped(
                f"the picture job from the earlier yes ({pending.get('job_id')}) ended "
                f"{status}; nothing more was sent and nothing was booked from it. "
                "Run draw-props again for a fresh price."
            )
        _run_batch_job(desk, run, batch, run.spine(spine_id), out)
    return _finish_batch(desk, run, ep, batch, out)


def run_draw_props(
    desk: Path,
    *,
    confirm_spend: bool = False,
    max_usd: float = DRAW_PROPS_MAX_USD,
    out: Any = None,
) -> list[Path]:
    """Draw every object picture the story owes, in one picture job, at the server's price.

    The first run prints the price and sends nothing; ``confirm_spend`` after the
    human's yes prints it again and draws. A run cut off after the yes is picked
    up by the next run, with no second charge. Object pictures are story-wide:
    this runs whatever episode the desk is on, and the episode only names the files.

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
        A bad ``max_usd``, the server's refusal, a yes that cannot be honoured, or a job that drew no
        new object picture.
    """

    out = out or sys.stdout
    if not math.isfinite(max_usd) or max_usd < 0:
        raise CommandStopped(
            f"--max-usd must be a dollar amount of 0 or more, not {max_usd}. Nothing was sent."
        )
    _hold_for_pitch(desk, "draw-props")
    _hold_for_look(desk, "draw-props")
    desk, state, run = _desk_session(desk)
    ep = state.episode_ordinal
    command = f"fictora-produce draw-props --desk {desk}"
    try:
        raw = load_production(desk).pending.get(_BATCH)
        if raw is not None:
            done = _resume_batch(desk, run, ep, raw, state.spine_id or "", out)
            if done is not None:
                return done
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
        if usd is None:
            print(
                f"{owed} object picture(s) owed; the server gave no usable price.",
                file=out,
            )
        else:
            print(
                f"{owed} object picture(s) owed; drawing them costs about ${usd:.2f} in all.",
                file=out,
            )
        if props_owed:
            print(f"  Objects: {_names(props_owed)}", file=out)
        production = load_production(desk)
        blocker = _blocker(
            owed=owed,
            usd=usd,
            cost=cost,
            max_usd=max_usd,
            cast_owed=cast_owed,
            props_owed=props_owed,
            shown=production.drawing_estimates.get(unit),
            confirm_spend=confirm_spend,
        )
        if blocker and not confirm_spend:
            print(
                f"Nothing was drawn. A yes cannot draw this yet: {blocker}.", file=out
            )
            return []
        if blocker:
            raise CommandStopped(
                f"draw-props --confirm-spend did NOT draw: {blocker}. Nothing was sent or charged. "
                f"Show the price to the human, then run `{command}` again on its own line."
            )
        if not confirm_spend:
            production.drawing_estimates[unit] = usd
            save_production(desk, production)
            print(
                "Nothing was drawn. Run again with --confirm-spend to draw.\n"
                f"Human yes, then `{command} --confirm-spend`.",
                file=out,
            )
            return []
        jobs = _picture_jobs(spine)
        batch = {
            "unit": unit,
            "spine_id": state.spine_id,
            "props": props_owed,
            "usd": usd,
            "owed": owed,
            "before": {pid: jobs.get(pid) for pid, _ in props_owed},
            "attempts": dict(production.attempts),
        }
        production.pending[_BATCH] = batch
        save_production(desk, production)
        print(
            f"Drawing with the human's yes: {owed} object picture(s), ${usd:.2f}.",
            file=out,
        )
        _run_batch_job(desk, run, batch, spine, out)
        return _finish_batch(desk, run, ep, batch, out)
    finally:
        run.client.close()


__all__ = [
    "DRAW_PROPS_MAX_USD",
    "run_add_props",
    "run_backdate_props",
    "run_draw_props",
    "run_missing_props",
]
