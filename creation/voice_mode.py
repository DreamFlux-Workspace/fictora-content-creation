"""Whose voices a show's takes speak in: one choice per show (founder decision, 2026-10-05).

The server keeps the choice on the spine (``voice_mode``, fictora-drama
per-show voice mode):

- ``locked``: each line is rendered in the character's locked voice (the cast
  card's ``voice_brief.provider_voice``) and the take films to that dialogue
  track (option C). The Voices gate applies: the human hears and keeps (or
  picks) every speaking voice before anything films.
- ``model``: the video model voices each character itself from the cast
  card's voice description, as every take did before option C. There is no
  locked voice to hear, so the Voices gate is skipped; finish lays the show's
  music as it did on those episodes.

A new show follows the server setting (locked on production). A show whose
earlier episodes were filmed with the model's voices stays on them unless the
human chooses otherwise. ``start --voice-mode`` records the desk's choice; it
is sent to the server once the story exists (and never over a choice the
server already stores, for example one made in the app). ``voice-mode --desk D
[--set locked|model]`` reads or changes it on an existing show.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, TextIO

import httpx

from creation.harness.http_util import api_error_text
from creation.post.desk import open_api, refresh_spine, spine_body
from creation.rules_epoch import is_legacy
from creation.voice_gate import locked_voices_needed, thought_and_narration_names

VoiceMode = Literal["locked", "model"]
VOICE_MODES: tuple[VoiceMode, ...] = ("locked", "model")
#: The server's route (GET reads, POST sets).
VOICE_MODE_ROUTE = "/v1/spines/{spine_id}/voice-mode"

#: What each mode means, in the words the kit prints.
VOICE_MODE_WORDS: Mapping[str, str] = {
    "locked": "locked voices (each character's voice on their cast card, rendered and filmed as the take's dialogue track)",
    "model": "the video model's own voices, from each character's voice description on the cast card",
}
SOURCE_WORDS: Mapping[str, str] = {
    "show": "set for this show",
    "inferred": "the voices this show's earlier episodes were filmed with",
    "default": "the default for a new show",
    "run": "this run only (operator override)",
    "older-server": "this Drama API has no voice-mode route yet (an older deploy), so its setting decides",
    "unreachable": "the Drama API could not be reached; read from the saved spine",
}
MODEL_GATE_SKIPPED = (
    "Voices gate skipped: this show uses the video model's own voices (voice mode `model`), so there is no "
    "locked voice to hear or keep. Each character sounds as their voice description on the cast card says."
)


class VoiceModeNotApplied(RuntimeError):
    """The server answered that the show does not take this voice mode: nothing was stored."""


class _Api(Protocol):
    """The slice of :class:`creation.harness.session.DramaApiRunSession` used here."""

    def get_optional(self, path: str) -> tuple[int, Any]: ...

    def post_optional(
        self, path: str, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> tuple[int, Any]: ...

    def spine(self, spine_id: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ShowVoices:
    """The voices the show's next take speaks in, and why."""

    mode: VoiceMode
    #: ``show`` | ``inferred`` | ``default`` (the server's), or ``older-server`` / ``unreachable``.
    source: str
    filmed_takes: int = 0
    model_voice_takes: int = 0
    #: Whether thoughts and narration need locked voices on this show. The server says so
    #: (``locked_voices_required`` on the voice-mode answer); a show whose video model keeps one
    #: voice per character gets ``False``. Absent (today's servers): ``True``, the rule as before.
    thoughts_need_locked: bool = True
    #: ``(name, seconds)`` of each character whose saved voice the next take sends (Wan 3.0 and HappyWan:
    #: ``kept_voices`` on the voice-mode answer). Empty on other models and on servers before 15 Dec 2026.
    kept: tuple[tuple[str, float], ...] = ()

    @property
    def locked(self) -> bool:
        """Whether the Voices gate applies (locked voices)."""

        return self.mode == "locked"

    @property
    def thoughts_wait(self) -> bool:
        """Whether a thought or narration line must wait until the voices are locked."""

        return not self.locked and self.thoughts_need_locked

    def line(self) -> str:
        """``Voices for the next take: … (why).``"""

        why = SOURCE_WORDS.get(self.source, self.source)
        if self.locked or not self.kept:
            return f"Voices for the next take: {VOICE_MODE_WORDS[self.mode]} ({why})."
        kept = ", ".join(f"{name} ({seconds:.1f} s)" for name, seconds in self.kept)
        return (
            f"Voices for the next take: the video model speaks in each kept voice for {kept}; anyone else "
            f"from their voice description on the cast card ({why})."
        )

    def gate_skipped(self) -> str:
        """Why a show on the video model's own voices has no Voices gate."""

        if not self.kept:
            return MODEL_GATE_SKIPPED
        return (
            "Voices gate skipped: this show uses the video model's own voices (voice mode `model`), so there is no "
            f"locked voice to hear or keep. The next take sends the kept voices of {', '.join(n for n, _ in self.kept)}, "
            "so they sound as they did before."
        )


def _spine_id(spine: Mapping[str, Any]) -> str:
    return str(spine_body(spine).get("spine_id") or "")


def _from_spine(spine: Mapping[str, Any], source: str) -> ShowVoices:
    stored = str(spine_body(spine).get("voice_mode") or "")
    if stored == "model":
        return ShowVoices("model", "show")
    if stored == "locked":
        return ShowVoices("locked", "show")
    return ShowVoices("locked", source)


def _kept_voices(rows: Any) -> tuple[tuple[str, float], ...]:
    return tuple(
        (str(row["name"]), float(row.get("seconds") or 0))
        for row in rows or ()
        if isinstance(row, Mapping) and row.get("name")
    )


def show_voices(run: _Api, spine: Mapping[str, Any]) -> ShowVoices:
    """Ask the server whose voices the show's next take speaks in (free).

    Parameters
    ----------
    run
        Open API session.
    spine
        The show's spine (its ``spine_id`` names the show).

    Returns
    -------
    ShowVoices
        The server's answer. On an older server (no route: a bare 404) or no
        connection, the spine's stored ``voice_mode`` when it has one, else
        ``locked`` (what such a server films with option C on).

    Raises
    ------
    RuntimeError
        Any other refusal.
    """

    sid = _spine_id(spine)
    try:
        status, answer = run.get_optional(VOICE_MODE_ROUTE.format(spine_id=sid))
    except httpx.TransportError:
        return _from_spine(spine, "unreachable")
    if 200 <= status < 300 and isinstance(answer, Mapping):
        mode = str(answer.get("voice_mode") or "")
        if mode in VOICE_MODES:
            return ShowVoices(
                mode,  # type: ignore[arg-type]
                str(answer.get("source") or "show"),
                int(answer.get("filmed_takes") or 0),
                int(answer.get("model_voice_takes") or 0),
                answer.get("locked_voices_required") is not False,
                _kept_voices(answer.get("kept_voices")),
            )
    error = answer.get("error") if isinstance(answer, Mapping) else None
    if status in (404, 405) and not (isinstance(error, Mapping) and error.get("code")):
        return _from_spine(spine, "older-server")
    raise RuntimeError(
        f"the server could not say which voices the show uses (HTTP {status}): {api_error_text(answer)}"
    )


def thoughts_need_locked(run: _Api, spine: Mapping[str, Any]) -> bool:
    """Whether the server says thoughts and narration need locked voices on this show (free).

    The kit's own pre-check follows the server: on a show the server says needs
    no locked voices (``locked_voices_required: false``) the kit stops nothing.
    When the server cannot answer, the rule holds as before; the server still
    refuses with ``locked_voices_required`` when it applies.
    """

    try:
        return show_voices(run, spine).thoughts_need_locked
    except RuntimeError:
        return True


def set_show_voices(
    run: _Api, spine: Mapping[str, Any], mode: VoiceMode
) -> dict[str, Any]:
    """Store ``mode`` as the show's voices (``POST …/voice-mode``, free).

    A stale spine version is read again and sent once more.

    Returns
    -------
    dict[str, Any]
        The server's answer (``previous_voice_mode``, ``changed``, ``applied``, ``notice``, …).

    Raises
    ------
    RuntimeError
        The server is older than the route, or refused the change.
    """

    if mode not in VOICE_MODES:
        raise ValueError(f"voice mode is locked or model, not {mode!r}")
    body = spine_body(spine)
    sid = _spine_id(body)
    path = VOICE_MODE_ROUTE.format(spine_id=sid)
    for attempt in (1, 2):
        status, answer = run.post_optional(
            path, {"spine_version": body.get("spine_version"), "voice_mode": mode}
        )
        if 200 <= status < 300 and isinstance(answer, Mapping):
            return dict(answer)
        error = answer.get("error") if isinstance(answer, Mapping) else None
        code = str(error.get("code") or "") if isinstance(error, Mapping) else ""
        if status == 409 and code == "spine_version_conflict" and attempt == 1:
            body = spine_body(run.spine(sid))
            continue
        if status in (404, 405) and not code:
            raise RuntimeError(
                "This Drama API has no voice-mode route yet (an older deploy): the show's voices follow the "
                "server setting. Nothing was changed."
            )
        if status == 409 and code == "locked_voices_not_offered":
            message = error.get("message") if isinstance(error, Mapping) else None
            raise VoiceModeNotApplied(
                f"Not changed: {message or f'{code} (HTTP {status})'}"
            )
        raise RuntimeError(
            f"the server refused the voice mode (HTTP {status}): {api_error_text(answer)}"
        )
    raise AssertionError("unreachable")


def set_outcome(answer: Mapping[str, Any], mode: str) -> str:
    """The line for the server's answer to a voice-mode set, read from ``changed`` and ``applied``.

    Raises
    ------
    VoiceModeNotApplied
        The server answered a change it did not store (an older server on a show whose video model
        keeps its own voices): nothing applies, so the kit says so instead of claiming a change.
    """

    changed, applied = bool(answer.get("changed")), bool(answer.get("applied"))
    if changed and not applied:
        before = str(answer.get("previous_voice_mode") or "")
        raise VoiceModeNotApplied(
            f"Not changed: the server did not store `{mode}`, so new takes still use "
            f"{VOICE_MODE_WORDS.get(before, before or 'the voices they used before')}."
        )
    if changed:
        return f"Voice mode set to `{mode}` for this show."
    if applied:
        return f"Voice mode `{mode}` is now stored for this show (new takes already used it)."
    return f"Voice mode `{mode}` already applies to this show; nothing changed."


def desk_voice_mode(desk: Path) -> str | None:
    """The desk's ``voice_mode`` (``start --voice-mode``), or ``None``."""

    from creation.production_config import load_production_config

    value = load_production_config(desk).voice_mode
    return value if value in VOICE_MODES else None


def _forget_desk_choice(desk: Path) -> None:
    from creation.production_config import (
        load_production_config,
        save_production_config,
    )

    config = load_production_config(desk)
    config.voice_mode = None
    save_production_config(desk, config)


def send_desk_choice(
    desk: Path, run: _Api, spine: Mapping[str, Any], *, out: TextIO | None = None
) -> None:
    """Send the desk's ``start --voice-mode`` to the server once the story exists.

    Only while the server stores no choice for the show: a choice made since
    (in the app, or with ``voice-mode --set``) is never overwritten. A server
    without the route is left alone, with a note. A mode the server says the
    show does not take is dropped from the desk after one note, so later
    steps neither send it again nor repeat the note.
    """

    wanted = desk_voice_mode(desk)
    body = spine_body(spine)
    if wanted is None or not _spine_id(body) or body.get("voice_mode") in VOICE_MODES:
        return
    names = thought_and_narration_names(body)
    if (
        wanted == "model"
        and names
        and not is_legacy(desk)
        and thoughts_need_locked(run, body)
    ):
        print(
            "Note: the desk's voice mode `model` (start --voice-mode) was not sent. "
            + locked_voices_needed(desk, names),
            file=out or sys.stderr,
        )
        return
    try:
        answer = set_show_voices(run, body, wanted)  # type: ignore[arg-type]
        set_outcome(answer, wanted)
    except VoiceModeNotApplied as exc:
        _forget_desk_choice(desk)
        print(
            f"Note: the desk's voice mode `{wanted}` (start --voice-mode) did not apply and is dropped from "
            f"the desk; the server's voices stand: {exc}",
            file=out or sys.stderr,
        )
        return
    except RuntimeError as exc:
        print(
            f"Note: the desk's voice mode `{wanted}` (start --voice-mode) did not apply: {exc}",
            file=out or sys.stderr,
        )
        return
    print(
        f"Voice mode `{wanted}` (from start --voice-mode) is now set for this show."
        + (f" {answer['notice']}" if answer.get("notice") else ""),
        file=out or sys.stderr,
    )


def voices_for_film(desk: Path, run: _Api, spine: Mapping[str, Any]) -> ShowVoices:
    """The desk's choice sent first (once), then the server's answer: what the next take speaks in."""

    send_desk_choice(desk, run, spine)
    return show_voices(run, spine)


def next_take_voices_line(desk: Path, run: _Api, spine: Mapping[str, Any]) -> str:
    """The line ``step``, the estimate and ``film`` print: whose voices the next take speaks in.

    Never stops the caller: a server that cannot answer is said in the line.
    """

    try:
        voices = voices_for_film(desk, run, spine)
    except RuntimeError as exc:
        return f"Voices for the next take: not known ({exc})."
    if voices.locked:
        return voices.line()
    return f"{voices.line()} No Voices gate: there is no locked voice to hear."


def run_voice_mode(
    desk: Path, *, set_to: str | None = None, out: TextIO | None = None
) -> ShowVoices:
    """``voice-mode --desk D [--set locked|model]``: read or change the show's voices (free).

    Parameters
    ----------
    desk
        Series desk bound to a story.
    set_to
        ``locked`` or ``model`` to store it for the show; ``None`` to read it.
    out
        Text stream.

    Returns
    -------
    ShowVoices
        The show's voices after the call.
    """

    from creation.production_config import (
        load_production_config,
        save_production_config,
    )
    from creation.production_state import load_production

    out = out or sys.stdout
    desk = desk.expanduser().resolve()
    episode = load_production(desk).episode_ordinal
    run = open_api(desk, episode)
    try:
        spine = refresh_spine(run, desk, episode)
        if set_to == "model" and not is_legacy(desk):
            names = thought_and_narration_names(spine)
            if names and thoughts_need_locked(run, spine):
                raise RuntimeError(
                    "Not changed: the show stays on locked voices. "
                    + locked_voices_needed(desk, names)
                )
        if set_to is not None:
            answer = set_show_voices(run, spine, set_to)  # type: ignore[arg-type]
            line = set_outcome(answer, set_to)
            config = load_production_config(desk)
            config.voice_mode = set_to
            save_production_config(desk, config)
            print(line, file=out)
            if answer.get("notice"):
                print(str(answer["notice"]), file=out)
        voices = show_voices(run, spine)
    finally:
        run.client.close()
    print(voices.line(), file=out)
    if voices.filmed_takes:
        print(
            f"Filmed so far: {voices.filmed_takes} take(s), {voices.model_voice_takes} of them with the "
            "video model's own voices. Filmed takes keep the voices they were filmed with.",
            file=out,
        )
    print(
        "Voices gate: applies (hear and keep every speaking voice before filming: "
        f"fictora-produce voice --desk {desk} --list)."
        if voices.locked
        else "Voices gate: skipped (there is no locked voice to hear).",
        file=out,
    )
    other = "model" if voices.locked else "locked"
    print(
        f"Change it: fictora-produce voice-mode --desk {desk} --set {other}", file=out
    )
    return voices


__all__ = [
    "MODEL_GATE_SKIPPED",
    "VOICE_MODES",
    "VOICE_MODE_ROUTE",
    "VOICE_MODE_WORDS",
    "ShowVoices",
    "VoiceMode",
    "VoiceModeNotApplied",
    "desk_voice_mode",
    "next_take_voices_line",
    "run_voice_mode",
    "send_desk_choice",
    "set_outcome",
    "set_show_voices",
    "show_voices",
    "voices_for_film",
]
