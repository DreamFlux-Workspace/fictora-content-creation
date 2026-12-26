"""Story objects: the things a story turns on, each with one picture every board and take keeps to.

fictora-drama ``story_props`` (founder-approved 9 Oct 2026): Hanakaze's carved
営業中 sign came back as a painted pink sakura on a board, because nothing held
its look. The server now gives the objects a story turns on (at most three an
episode) a prop card when the episode is written and draws ONE picture per
object (fictora-drama #1716: kept with no ask, drawn as the storyboard run's
last step from its storyboard cell, or with the cast when a cast picture run
comes first), and every board and take from then on keeps to it. A first
picture lands approved; a redraw waits for ``approve --gate plates``.

The kit says which objects an episode added right after ``author``; an object
never routes an episode through the plates gate. A plates step the cast needs
anyway prices the objects that run draws. A server without the feature sends
no ``props``: nothing changes.

An object the server only suggested before 14 Nov 2026 (``proposed: true`` on
the card) is never priced or held for by the kit.
The kit reads the server's mark and never keeps its own list: ``author`` and
``props`` say it is waiting, ``keep-prop`` is the yes (free), ``remove-prop``
the no (free).
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Collection, Literal, Mapping

from creation.desk_media_urls import drawn_cast_rows

#: Every episode at once: an object written for a later episode is still a picture the story owes.
ANY_EPISODE = 10**6

PictureState = Literal["suggested", "none", "drawn", "stale-redraw-asked", "approved"]


def _cards(spine: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        card
        for card in spine.get("props") or []
        if isinstance(card, Mapping) and card.get("prop_id")
    ]


def prop_name_key(name: Any) -> str:
    """An object's name as ``--prop`` matches it: spacing and case ignored, every letter kept."""

    return " ".join(str(name or "").split()).casefold()


def props_matching(
    cards: list[Mapping[str, Any]], wanted: Any
) -> list[Mapping[str, Any]]:
    """The objects ``--prop wanted`` finds: the one with that ``prop_id``, else every object with that name."""

    wanted = str(wanted or "").strip()
    by_id = [card for card in cards if str(card["prop_id"]) == wanted]
    key = prop_name_key(wanted)
    return by_id or [
        card for card in cards if key and prop_name_key(card.get("name")) == key
    ]


def prop_to_type(cards: list[Mapping[str, Any]], card: Mapping[str, Any]) -> str:
    """What a printed command passes as ``--prop``: the name when it finds only this object, else the ``prop_id``."""

    name = str(card.get("name") or "")
    found = props_matching(cards, name)
    alone = len(found) == 1 and str(found[0]["prop_id"]) == str(card["prop_id"])
    return name if alone else str(card["prop_id"])


def is_suggested(card: Mapping[str, Any]) -> bool:
    """Whether the server only suggested this object and is waiting for the human's yes (``proposed``)."""

    return card.get("proposed") is True


def _props(spine: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The objects the story keeps: a suggestion is never drawn, priced or held for."""

    return [card for card in _cards(spine) if not is_suggested(card)]


def suggested_objects(spine: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(prop_id, name)`` of each object the server suggested and the human has not kept, in card order."""

    return [
        (str(card["prop_id"]), str(card.get("name") or card["prop_id"]))
        for card in _cards(spine)
        if is_suggested(card)
    ]


def waiting_suggestions_text(spine: Mapping[str, Any], *, command: str) -> str | None:
    """Why a picture job must not run while suggested objects wait for the human's yes, or ``None``.

    The job (``cast/enrol``) keeps and draws suggestions at a price the kit never shows.
    """

    waiting = suggested_objects(spine)
    if not waiting:
        return None
    names = ", ".join(name for _, name in waiting)
    return (
        f"{len(waiting)} suggested object(s) are waiting: {names}. The picture job would draw them too, "
        f"so keep each with `keep-prop` or remove it with `remove-prop` first, then run {command} again. "
        "Nothing was sent."
    )


def _latest_pictures(spine: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for asset in spine.get("media_assets") or []:
        if (
            isinstance(asset, Mapping)
            and asset.get("relation_type") == "prop"
            and asset.get("kind", "still") == "still"
        ):
            latest[str(asset.get("relation_id"))] = asset
    return latest


def _shown_by(card: Mapping[str, Any], episode: int) -> bool:
    start = card.get("intro_episode_ordinal")
    return start is None or int(start) <= episode


def objects_to_draw(spine: Mapping[str, Any], *, episode: int) -> list[tuple[str, str]]:
    """Story objects used by ``episode`` with no current picture: a cast picture run draws them with the cast.

    Parameters
    ----------
    spine
        Spine JSON.
    episode
        The episode about to be drawn.

    Returns
    -------
    list[tuple[str, str]]
        ``(prop_id, name)`` of each object never drawn, or whose redraw was
        asked for (stale), in card order.
    """

    pictures = _latest_pictures(spine)
    found: list[tuple[str, str]] = []
    for card in _props(spine):
        if not _shown_by(card, episode):
            continue
        picture = pictures.get(str(card["prop_id"]))
        if picture is None or not picture.get("url") or picture.get("stale"):
            found.append(
                (str(card["prop_id"]), str(card.get("name") or card["prop_id"]))
            )
    return found


def objects_owing_approval(
    spine: Mapping[str, Any], *, episode: int
) -> list[tuple[str, str]]:
    """Story objects used by ``episode`` without an approved, current picture (owed, or a redraw waiting for a yes).

    Parameters
    ----------
    spine
        Spine JSON.
    episode
        The episode about to be boarded.

    Returns
    -------
    list[tuple[str, str]]
        ``(prop_id, name)`` in card order; empty when every one is approved.
    """

    pictures = _latest_pictures(spine)
    return [
        (str(card["prop_id"]), str(card.get("name") or card["prop_id"]))
        for card in _props(spine)
        if _shown_by(card, episode)
        and not (
            (picture := pictures.get(str(card["prop_id"]))) is not None
            and picture.get("url")
            and not picture.get("stale")
            and picture.get("review_state") == "approved"
        )
    ]


def object_picture_urls(
    spine: Mapping[str, Any], *, only: Collection[str] | None = None
) -> list[tuple[str, str]]:
    """Current object pictures to save next to the plates.

    Parameters
    ----------
    spine
        Spine JSON after the plates step.
    only
        Prop ids to return; None returns every object with a current picture.

    Returns
    -------
    list[tuple[str, str]]
        ``(file stem, url)`` per picture, in card order.
    """

    pictures = _latest_pictures(spine)
    rows: list[tuple[str, str]] = []
    for card in _props(spine):
        prop_id = str(card["prop_id"])
        if only is not None and prop_id not in only:
            continue
        picture = pictures.get(prop_id)
        if picture is None or not picture.get("url") or picture.get("stale"):
            continue
        rows.append((object_slug(card), str(picture["url"])))
    return rows


def object_slug(card: Mapping[str, Any]) -> str:
    """The file-name stem of an object's picture (``object-wooden-sign``), as the plates step saves it."""

    prop_id = str(card.get("prop_id") or "")
    slug = re.sub(
        r"[^a-z0-9]+", "-", str(card.get("name") or prop_id).casefold()
    ).strip("-")
    return f"object-{slug or prop_id}"


def prop_cards(spine: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The story's objects (``spine.props``), suggestions included, in card order; empty on a server without them."""

    return _cards(spine)


def picture_state(spine: Mapping[str, Any], prop_id: str) -> PictureState:
    """Where one object's picture stands: ``suggested``, ``none``, ``drawn``, ``stale-redraw-asked`` or ``approved``.

    Parameters
    ----------
    spine
        Spine JSON.
    prop_id
        The object's ``prop_id``.

    Returns
    -------
    str
        ``suggested`` (the server suggested it; nothing is drawn until
        ``keep-prop``), ``none`` (never drawn), ``stale-redraw-asked`` (a redraw was asked; the
        next picture run draws it), ``approved`` (current and approved with the
        cast), else ``drawn`` (current, waiting for the human's yes).
    """

    if any(
        str(card["prop_id"]) == prop_id and is_suggested(card) for card in _cards(spine)
    ):
        return "suggested"
    picture = _latest_pictures(spine).get(prop_id)
    if picture is None or not picture.get("url"):
        return "none"
    if picture.get("stale"):
        return "stale-redraw-asked"
    if picture.get("review_state") == "approved":
        return "approved"
    return "drawn"


def cast_owing_plates(spine: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Drawn characters with no current plate on the story (never drawn, or a redraw asked).

    Parameters
    ----------
    spine
        Spine JSON.

    Returns
    -------
    list[tuple[str, str]]
        ``(cast_id, name)`` in spine order.
    """

    current = {
        str(asset.get("relation_id"))
        for asset in spine.get("media_assets") or []
        if isinstance(asset, Mapping)
        and asset.get("relation_type") == "cast_card"
        and not asset.get("stale")
        and asset.get("url")
    }
    return [
        (str(row["cast_id"]), str(row.get("name") or row["cast_id"]))
        for row in drawn_cast_rows(dict(spine))
        if str(row["cast_id"]) not in current
        and not any(
            row.get(key)
            for key in ("image_url", "portrait_url", "full_body_url", "url")
        )
    ]


def owed_pictures(
    spine: Mapping[str, Any], *, episode: int = ANY_EPISODE
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """What one picture run (``cast/enrol``) owes now: ``(characters, objects)``, each ``(id, name)``.

    The server draws only these (a current picture is reused at $0), one
    still each.

    Parameters
    ----------
    spine
        Spine JSON.
    episode
        Objects used up to this episode; every object by default.

    Returns
    -------
    tuple[list[tuple[str, str]], list[tuple[str, str]]]
        Characters with no current plate, objects with no current picture.
    """

    return cast_owing_plates(spine), objects_to_draw(spine, episode=episode)


def finite_usd(value: Any) -> float | None:
    """A server price as dollars: a finite number of 0 or more, else ``None`` (never a bool or text)."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


class ObjectPriceUnreadable(RuntimeError):
    """The server's object price could not be read (not an older server): nothing may be priced or sent."""


def server_objects_owed(run: Any, spine_id: str) -> tuple[int, float] | None:
    """The server's count and price of every object picture its picture job draws, story-wide.

    Reads ``GET /v1/spines/{id}/story-objects/missing`` (``pictures_owed``, ``draw_cost_usd``), the
    same answer ``draw-props`` prices from. The kit never prices objects itself.

    Parameters
    ----------
    run
        Session with ``get_optional``.
    spine_id
        The story.

    Returns
    -------
    tuple[int, float] | None
        ``(pictures_owed, draw_cost_usd)``; ``None`` for an older server (route absent, 404 or 405,
        or a 200 without a usable count and price).

    Raises
    ------
    ObjectPriceUnreadable
        Any other status (a 5xx that stays after one more ask, 401, 403): the server may be
        pricing higher than the kit knows.
    """

    path = f"/v1/spines/{spine_id}/story-objects/missing"
    status, report = run.get_optional(path)
    if status == 500:
        status, report = run.get_optional(path)
    if status in (404, 405):
        return None
    if status != 200:
        raise ObjectPriceUnreadable(
            f"Could not read the server's object price (HTTP {status}); nothing was sent. Run again."
        )
    if not isinstance(report, Mapping):
        return None
    owed = report.get("pictures_owed")
    usd = finite_usd(report.get("draw_cost_usd"))
    if isinstance(owed, bool) or not isinstance(owed, int) or owed < 0 or usd is None:
        return None
    return owed, usd


def owed_digest(ids: Collection[str], *, attempt: int = 0) -> str:
    """A short hash naming one set of owed pictures (and the run's attempt), for an enrol key."""

    text = ",".join(sorted(ids)) + (f"#{attempt}" if attempt else "")
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def new_objects(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[tuple[str, str, str]]:
    """The story objects ``after`` has that ``before`` did not, in card order."""

    known = {str(card["prop_id"]) for card in _cards(before)}
    cards = _cards(after)
    return [
        (
            str(card["prop_id"]),
            str(card.get("name") or card["prop_id"]),
            prop_to_type(cards, card),
        )
        for card in cards
        if str(card["prop_id"]) not in known
    ]


def new_objects_notice(
    found: list[tuple[str, str, str]],
    *,
    suggested: Collection[str] = (),
    desk: str = "D",
) -> list[str]:
    """The lines ``author`` prints for each story object the episode added.

    Parameters
    ----------
    found
        ``(prop_id, name, ref)`` of each new object (:func:`new_objects`); ``ref`` goes in printed commands.
    suggested
        The ``prop_id`` s the server only suggested (``proposed``): nothing is
        drawn or paid for them until the human says yes.
    desk
        The desk, for the commands printed.
    """

    lines: list[str] = []
    for prop_id, name, ref in found:
        if prop_id in suggested:
            lines.append(
                f"story object suggested: {name} ({prop_id}). Nothing is drawn or paid unless the human "
                f'says yes. Keep it: `fictora-produce keep-prop --desk {desk} --prop "{ref}"` (free; the '
                f"server then draws its picture once). Not needed: "
                f'`fictora-produce remove-prop --desk {desk} --prop "{ref}"` (free). Left alone, boards draw '
                "it from the story's words."
            )
        else:
            lines.append(
                f"story object added: {name} ({prop_id}) — the server draws its picture once, from the storyboard "
                "that first shows it, with no yes needed; every later board and take keeps to it"
            )
    return lines


__all__ = [
    "ANY_EPISODE",
    "cast_owing_plates",
    "finite_usd",
    "is_suggested",
    "new_objects",
    "new_objects_notice",
    "object_picture_urls",
    "object_slug",
    "ObjectPriceUnreadable",
    "objects_owing_approval",
    "objects_to_draw",
    "owed_digest",
    "owed_pictures",
    "picture_state",
    "prop_cards",
    "prop_name_key",
    "prop_to_type",
    "props_matching",
    "server_objects_owed",
    "suggested_objects",
    "waiting_suggestions_text",
]
