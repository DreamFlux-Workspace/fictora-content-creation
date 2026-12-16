from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, TextIO

import httpx

from creation.harness.http_util import envelope_code, older_server

#: Exit code when the answer was not saved.
NOT_SAVED = 2
VERSION_CONFLICT = "spine_version_conflict"
NOT_ASKED = "music_feeling_not_asked"
EPISODE_FINISHED = "music_feeling_episode_finished"
FILM_ASK_LOCKED = "film_ask_locked"
ALREADY_DECIDED = "The music for this episode is already decided."

OLDER_SERVER = "This server doesn't ask about music yet. Nothing was changed."
FEW_CUES_OLDER_SERVER = (
    "This server can't play music as a few cues yet. Nothing was changed."
)


class _Api(Protocol):
    def get_optional(self, path: str) -> tuple[int, Any]: ...

    def post_optional(
        self, path: str, body: dict[str, Any], *, idempotency_key: str | None = None
    ) -> tuple[int, Any]: ...


def route(spine_id: str, episode_id: str) -> str:
    return f"/v1/spines/{spine_id}/episodes/{episode_id}/music-feeling"


def _error_text(status: int, body: Any) -> str:
    if isinstance(body, Mapping):
        error = body.get("error")
        message = (
            error.get("message") if isinstance(error, Mapping) else None
        ) or body.get("detail")
        if message:
            return f"HTTP {status}: {message}"
    return f"HTTP {status}: {body}"


def _options(view: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [o for o in view.get("options") or [] if isinstance(o, Mapping)]


def answer_words(view: Mapping[str, Any]) -> str:
    """The saved answer as the operator reads it, using the server's own option labels."""

    answer = view.get("answer")
    if not isinstance(answer, Mapping):
        return "not answered yet, so the server picks the music it uses for this show"
    if answer.get("kind") == "server_pick":
        return "music, in a feeling the server picks (New music was asked for with no feeling)"
    for option in _options(view):
        if not _same_option(option, answer):
            continue
        if option.get("kind") == "own_words":
            return f'{option.get("label")} "{answer.get("text")}"'
        return str(option.get("label"))
    return str(answer.get("kind"))


def question_lines(view: Mapping[str, Any], episode: int) -> list[str]:
    lines = [f"Music for episode {episode}: {view.get('line')}"]
    for number, option in enumerate(_options(view), start=1):
        description = option.get("description")
        lines.append(
            f"  {number}. {option.get('label')}"
            + (f": {description}" if description else "")
        )
    lines.append(f"Answer: {answer_words(view)}.")
    return lines


def pick_option(view: Mapping[str, Any], choice: int) -> Mapping[str, Any] | str:
    """Option ``choice`` (1-based, the server's order), or why there is none."""

    options = _options(view)
    if not 1 <= choice <= len(options):
        return f"pick 1 to {len(options)}"
    return options[choice - 1]


def _same_option(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return (
        a.get("kind") is not None
        and a.get("kind") == b.get("kind")
        and (a.get("kind") != "suggested" or a.get("index") == b.get("index"))
    )


def answer_body(
    view: Mapping[str, Any],
    option: Mapping[str, Any],
    words: str | None,
    *,
    few_cues: bool = False,
) -> dict[str, Any] | str:
    """The ``POST`` body for ``option`` of ``view``, or why it can't be sent."""

    kind = option.get("kind")
    if kind == "own_words":
        if not (words or "").strip():
            own = _own_words_number(_options(view))
            return f'{own} needs the words too, in quotes: {own} "warm and hopeful"'
        answer: dict[str, Any] = {"kind": kind, "text": words.strip()}
    elif words is not None:
        own = _own_words_number(_options(view))
        return (
            f"only {own} takes your own words"
            if own
            else "this question has no option that takes your own words"
        )
    elif kind == "suggested":
        answer = {"kind": kind, "index": option.get("index")}
    else:
        answer = {"kind": kind}
    body = {"spine_version": view.get("spine_version"), "answer": answer}
    return {**body, "cue_density": "few"} if few_cues else body


def _own_words_number(options: list[Mapping[str, Any]]) -> int | None:
    return next(
        (n for n, o in enumerate(options, start=1) if o.get("kind") == "own_words"),
        None,
    )


def how_to_answer(desk: Path, episode: int, view: Mapping[str, Any]) -> str:
    command = f"fictora-produce music-feeling --desk {desk} --episode {episode}"
    options = _options(view)
    own = _own_words_number(options)
    plain = [n for n in range(1, len(options) + 1) if n != own]
    text = f"To answer: {command} {'|'.join(map(str, plain))}"
    if own:
        text += f', or {command} {own} "your own words"'
    return f"{text}."


def film_lines(desk: Path, run: _Api, spine_id: str, episode: int) -> list[str]:
    """The question to print before a film; empty on an older server, a finished episode or a failed read.

    Never stops the film. Read this before the film reads the spine: the first read of the question
    writes the episode's two feelings onto the spine, which moves its version.
    """

    from creation.post.server_finish import _desk_episode_id

    try:
        status, view = run.get_optional(
            route(spine_id, _desk_episode_id(desk, episode))
        )
    except httpx.HTTPError:
        return []
    if status >= 400 or not isinstance(view, Mapping) or not view.get("answerable"):
        return []
    return [
        *question_lines(view, episode),
        how_to_answer(desk, episode, view),
        "Filming goes ahead either way; the answer can change until the film is queued or running.",
    ]


def _post(
    run: _Api,
    path: str,
    view: Mapping[str, Any],
    option: Mapping[str, Any],
    words: str | None,
    few_cues: bool,
) -> tuple[int, Any] | str:
    body = answer_body(view, option, words, few_cues=few_cues)
    if isinstance(body, str):
        return body
    return run.post_optional(path, body)


def _decided(out: TextIO) -> int:
    print(f"{ALREADY_DECIDED} Nothing was changed.", file=out)
    return NOT_SAVED


def ask(
    run: _Api,
    *,
    desk: Path,
    spine_id: str,
    episode_id: str,
    episode: int,
    choice: int | None,
    words: str | None,
    out: TextIO,
    few_cues: bool = False,
) -> int:
    """Print the question, or send the answer (one refetch and retry on a stale version)."""

    path = route(spine_id, episode_id)
    status, view = run.get_optional(path)
    if older_server(status, view):
        print(OLDER_SERVER, file=out)
        return 0
    if status >= 400 or not isinstance(view, Mapping):
        print(
            f"!! could not read the question ({_error_text(status, view)}).", file=out
        )
        return NOT_SAVED
    if choice is None:
        for line in question_lines(view, episode):
            print(line, file=out)
        if view.get("answerable"):
            print(how_to_answer(desk, episode, view), file=out)
        else:
            print(ALREADY_DECIDED, file=out)
        return 0
    if not view.get("answerable"):
        return _decided(out)
    option = pick_option(view, choice)
    if isinstance(option, str):
        print(f"!! not saved: {option}.", file=out)
        return NOT_SAVED
    sent = _post(run, path, view, option, words, few_cues)
    if (
        not isinstance(sent, str)
        and sent[0] == 409
        and envelope_code(sent[1])
        in (
            VERSION_CONFLICT,
            NOT_ASKED,
        )
    ):
        status, view = run.get_optional(path)
        if status >= 400 or not isinstance(view, Mapping):
            print(f"!! not saved ({_error_text(status, view)}).", file=out)
            return NOT_SAVED
        again = next((o for o in _options(view) if _same_option(o, option)), None)
        if again is None:
            print(
                f'!! not saved: "{option.get("label")}" is no longer offered. Nothing was changed.',
                file=out,
            )
            return NOT_SAVED
        sent = _post(run, path, view, again, words, few_cues)
    if isinstance(sent, str):
        print(f"!! not saved: {sent}.", file=out)
        return NOT_SAVED
    status, saved = sent
    if status == 409 and envelope_code(saved) == EPISODE_FINISHED:
        print(
            f"Episode {episode} is finished, so its music can't change now. Nothing was changed.",
            file=out,
        )
        return NOT_SAVED
    if status == 409 and envelope_code(saved) == FILM_ASK_LOCKED:
        return _decided(out)
    if older_server(status, saved):
        print(OLDER_SERVER, file=out)
        return 0
    if few_cues and status == 422 and "cue_density" in str(saved):
        print(FEW_CUES_OLDER_SERVER, file=out)
        return NOT_SAVED
    if status >= 400 or not isinstance(saved, Mapping):
        print(f"!! not saved ({_error_text(status, saved)}).", file=out)
        return NOT_SAVED
    print("Saved on the server.", file=out)
    for line in question_lines(saved, episode):
        print(line, file=out)
    return 0


def run_music_feeling(
    desk: Path,
    *,
    episode: int,
    choice: int | None = None,
    words: str | None = None,
    few_cues: bool = False,
    out: TextIO | None = None,
) -> int:
    """``fictora-produce music-feeling``: the server's question, or the operator's answer to it.

    Returns
    -------
    int
        ``0`` shown, saved, or skipped on an older server; :data:`NOT_SAVED` when an answer was not saved.
    """

    from creation import episode_commands as ec
    from creation.post.server_finish import _desk_episode_id

    desk, state, run = ec._desk_session(desk.expanduser().resolve())
    try:
        return ask(
            run,
            desk=desk,
            spine_id=state.spine_id or "",
            episode_id=_desk_episode_id(desk, episode),
            episode=episode,
            choice=choice,
            words=words,
            out=out or sys.stdout,
            few_cues=few_cues,
        )
    finally:
        run.client.close()
