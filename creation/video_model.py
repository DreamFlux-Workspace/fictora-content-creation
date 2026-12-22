from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

import httpx

from creation.attach_story import open_session
from creation.harness.http_util import api_error_text, envelope_error
from creation.music_switch import NOT_DONE
from creation.production_state import load_production

#: The kit's old spelling of the one target a server without the model list accepts.
OLD_TARGET = "wan-3-0"
OLD_SERVER = "This server doesn't offer {what} yet. Nothing was sent."
NOT_OWNER_HINT = (
    "The server found no story this desk owns. Only the owner can move a story: a desk made "
    "with start or bind owns its story; a story attached from the creator app moves from the app."
)


def video_model_path(story_id: str) -> str:
    return f"/v1/stories/{quote(story_id, safe='')}/video-model"


def _story_id(session: Any, spine_id: str) -> tuple[str | None, str]:
    status, body = session.get_optional(f"/v1/spines/{quote(spine_id, safe='')}")
    if status >= 300 or not isinstance(body, Mapping):
        return None, f"HTTP {status}: {api_error_text(body)}"
    story_id = body.get("story_id")
    if not story_id:
        return None, "The server did not name this desk's story. Nothing was sent."
    return str(story_id), ""


def _key(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(".", "_")


def _same(a: Any, b: Any) -> bool:
    return bool(_key(a)) and _key(a) == _key(b)


def _qualities(model: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [q for q in model.get("qualities") or [] if isinstance(q, Mapping)]


def _price(item: Mapping[str, Any]) -> str:
    return str(item.get("price_note") or "").strip()


def _films_at(
    offer: Mapping[str, Any], model: Mapping[str, Any], quality: Mapping[str, Any]
) -> bool:
    return bool(model.get("current")) and _same(
        quality.get("id"), offer.get("video_quality")
    )


def _model_lines(offer: Mapping[str, Any]) -> list[str]:
    lines = [str(offer.get("title") or "Video model")]
    models = [m for m in offer.get("models") or [] if isinstance(m, Mapping)]
    for model in models:
        mark = " (current)" if model.get("current") else ""
        lines.append(
            f"  {model.get('video_model')}{mark}: {model.get('label') or ''}"
            + (f" - {model['note']}" if model.get("note") else "")
        )
        if _price(model):
            lines.append(f"    {_price(model)}")
        for quality in _qualities(model):
            now = " (current)" if _films_at(offer, model, quality) else ""
            lines.append(
                f"    quality {quality.get('id')}{now}: {quality.get('label') or ''}"
                + (f" - {quality['note']}" if quality.get("note") else "")
                + (f" ({_price(quality)})" if _price(quality) else "")
            )
    if offer.get("applies_note"):
        lines.append(str(offer["applies_note"]))
    return lines


def _nothing_to_choose(models: list[Mapping[str, Any]]) -> bool:
    return not any(not m.get("current") or _qualities(m) for m in models)


def _pick(
    offer: Mapping[str, Any], target: str | None, quality: str | None
) -> tuple[dict[str, Any], list[str], str]:
    """The change to send, the price notes that go with it, and a refusal ('' when fine)."""

    models = [m for m in offer.get("models") or [] if isinstance(m, Mapping)]
    chosen = next((m for m in models if m.get("current")), None)
    body: dict[str, Any] = {}
    notes: list[str] = []
    if target:
        chosen = next(
            (
                m
                for m in models
                if _same(target, m.get("video_model"))
                or _same(target, m.get("lane_id"))
            ),
            None,
        )
        if chosen is None:
            names = ", ".join(str(m.get("video_model")) for m in models) or "none"
            return (
                {},
                [],
                f"{target!r} is not a video model this story can choose now. It can choose: {names}.",
            )
        body["video_model"] = chosen["video_model"]
        if not chosen.get("current") and _price(chosen):
            notes.append(_price(chosen))
    if quality:
        listed = _qualities(chosen) if chosen else []
        found = next((q for q in listed if _same(quality, q.get("id"))), None)
        if found is None:
            names = ", ".join(str(q.get("id")) for q in listed) or "none"
            which = chosen.get("video_model") if chosen else "this story's model"
            return (
                {},
                [],
                f"video quality {quality!r} is not offered on {which}. Qualities you can use: {names}.",
            )
        body["video_quality"] = found["id"]
        if _price(found) and not _films_at(offer, chosen or {}, found):
            notes.append(_price(found))
    return body, notes, ""


def _refusal(status: int, body: Any, err: TextIO) -> int:
    print(f"HTTP {status}: {api_error_text(body)}", file=err)
    if (envelope_error(body) or {}).get("code") == "story_not_found":
        print(NOT_OWNER_HINT, file=err)
    return NOT_DONE


def _no_list(status: int, body: Any) -> bool:
    return status in (404, 405) and not envelope_error(body)


def run_video_model(
    desk: Path,
    target: str | None = None,
    *,
    quality: str | None = None,
    yes: bool = False,
    opener: Callable[[str, Path], Any] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Show what the desk's story can choose, or change its video model and quality.

    The server owns the options, notes, prices and rules; this prints them. A change is first
    previewed; when the server has a notice or a price note, nothing changes without ``yes``.

    Parameters
    ----------
    desk
        The desk; its saved session must own the story.
    target
        A model name from the server's list, or the old ``wan-3-0``. ``None`` keeps the model.
    quality
        A quality the server lists for the model. ``None`` keeps it.
    yes
        Say yes to the preview's notice and price notes.
    opener
        ``(session_id, out_dir) -> session``; ``open_session`` by default.
    out
        Where the server's toast, lane and quality are printed.
    err
        Where a refusal is printed.

    Returns
    -------
    int
        ``0`` when listed or changed, ``2`` otherwise.
    """

    out = out or sys.stdout
    err = err or sys.stderr
    try:
        state = load_production(desk.expanduser().resolve())
    except (FileNotFoundError, ValueError) as exc:
        print(f"{desk} is not a desk: {exc}. Nothing was sent.", file=err)
        return NOT_DONE
    if not state.spine_id:
        print(f"{desk} has no story yet. Nothing was sent.", file=err)
        return NOT_DONE
    session = (opener or open_session)(state.session_id, desk / "api")
    try:
        story_id, problem = _story_id(session, state.spine_id)
        if story_id is None:
            print(problem, file=err)
            return NOT_DONE
        path = video_model_path(story_id)
        status, offer = session.get_optional(path)
        if _no_list(status, offer):
            return _old_server(session, path, target, quality, out, err)
        if status >= 300 or not isinstance(offer, Mapping):
            return _refusal(status, offer, err)
        models = [m for m in offer.get("models") or [] if isinstance(m, Mapping)]
        if not target and not quality:
            if _nothing_to_choose(models):
                print("There is nothing to choose for this story right now.", file=out)
            else:
                print("\n".join(_model_lines(offer)), file=out)
            return 0
        change, notes, problem = _pick(offer, target, quality)
        if problem:
            print(f"{problem} Nothing was sent.", file=err)
            return NOT_DONE
        status, preview = session.post_optional(path, {**change, "preview": True})
        if status >= 300 or not isinstance(preview, Mapping):
            return _refusal(status, preview, err)
        notice = preview.get("notice")
        said = [str(n) for n in notice] if isinstance(notice, list) else []
        lines = said + [n for n in notes if n not in said]
        if lines and not yes:
            print("\n".join(lines), file=out)
            print(
                "Nothing was changed. Run the same command with --yes to change it.",
                file=err,
            )
            return NOT_DONE
        status, body = session.post_optional(path, change)
    except httpx.HTTPError as exc:
        print(f"The server could not be reached: {exc}", file=err)
        return NOT_DONE
    finally:
        session.client.close()
    return _print_done(status, body, out, err)


def _old_server(
    session: Any,
    path: str,
    target: str | None,
    quality: str | None,
    out: TextIO,
    err: TextIO,
) -> int:
    if quality or (target and target != OLD_TARGET):
        print(OLD_SERVER.format(what="that choice"), file=err)
        return NOT_DONE
    if not target:
        print(OLD_SERVER.format(what="a list of video models"), file=err)
        return NOT_DONE
    status, body = session.post_optional(path, {"video_model": "wan_3_0"})
    return _print_done(status, body, out, err)


def _print_done(status: int, body: Any, out: TextIO, err: TextIO) -> int:
    if status >= 300 or not isinstance(body, Mapping) or not body.get("video_lane"):
        return _refusal(status, body, err)
    if body.get("toast"):
        print(body["toast"], file=out)
    print(f"Video lane: {body['video_lane']}", file=out)
    if body.get("video_quality"):
        print(f"Video quality: {body['video_quality']}", file=out)
    return 0
