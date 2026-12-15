"""The human's opening action: how an episode's first shot moves.

Approved item #6 (Motion & Physics Review, 13 Oct 2026): cell 1 often drew a
still pose and the real action arrived about 2.5 s in (L-20261005-17, Sighted
ep 4, NOCLIP ep 3). The server takes an optional ``opening_action`` ("she kicks
the door open") on the draft (episode 1) and on ``pilot-episodes/{n}/author``
(episode 2 on); it pins beat 1's motion and the board's first cell to it.
Empty sends nothing: the server's take-1 writer then picks the opening action
itself (founder, 13 Oct 2026: never ask the human). The flag is an operator
override for when the human says it unprompted.
"""

from __future__ import annotations

#: Most characters the server takes (``OPENING_ACTION_MAX_CHARS`` in fictora-drama).
OPENING_ACTION_LIMIT = 200


class OpeningActionRefused(ValueError):
    """An opening action the kit will not send (too long)."""


def clean_opening_action(text: str | None) -> str | None:
    """Return the opening action as the server reads it: one line, blank is none.

    Parameters
    ----------
    text
        The human's words, from ``--opening-action``.

    Returns
    -------
    str | None
        Whitespace collapsed, or ``None`` when blank.

    Raises
    ------
    OpeningActionRefused
        It is longer than :data:`OPENING_ACTION_LIMIT` characters.
    """

    cleaned = " ".join((text or "").split()) or None
    if cleaned is not None and len(cleaned) > OPENING_ACTION_LIMIT:
        raise OpeningActionRefused(
            f"--opening-action is {len(cleaned)} characters; the server takes at most {OPENING_ACTION_LIMIT}. "
            'Nothing was sent. Keep only how the first shot moves ("she kicks the door open").'
        )
    return cleaned


__all__ = [
    "OPENING_ACTION_LIMIT",
    "OpeningActionRefused",
    "clean_opening_action",
]
