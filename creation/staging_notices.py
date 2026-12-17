"""The server's staging notices: who a boards run or redraw added to, moved within or took out of a shot."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

HEADER = "The server changed who is in a shot:"


def staging_notice_lines(terminal: Any) -> list[str]:
    """The server's own sentences for a finished boards job, under a short header.

    Parameters
    ----------
    terminal
        The completed ``/v1/video-generations/{id}`` JSON. The notices sit in
        ``output.staging_notices`` (or ``result``), each with a ``message``.

    Returns
    -------
    list[str]
        The header and one line per notice, the ``message`` exactly as sent.
        Empty when there are none; entries without a text message are skipped.
    """

    if not isinstance(terminal, Mapping):
        return []
    for key in ("output", "result"):
        holder = terminal.get(key)
        found = holder.get("staging_notices") if isinstance(holder, Mapping) else None
        if isinstance(found, list) and found:
            break
    else:
        return []
    messages = [
        entry["message"]
        for entry in found
        if isinstance(entry, Mapping)
        and isinstance(entry.get("message"), str)
        and entry["message"].strip()
    ]
    return [HEADER, *(f"  {message}" for message in messages)] if messages else []
