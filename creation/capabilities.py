"""What the deploy's ``GET /v1/capabilities`` says: its route, schema and edit limits."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

#: The route that lists the deploy's capabilities.
CAPABILITIES_PATH = "/v1/capabilities"
#: The ``schema_version`` the kit reads.
CAPABILITIES_SCHEMA = "fictora.drama-capabilities.v1"
#: The server has the Fast or Slow episode cut. An older server answers 422 to ``cut_speed``, so it is
#: sent only when the server lists this.
CUT_SPEED = "cut_speed"
#: What the operator reads when a cut was asked for on a server without it.
NO_CUT_CHOICE = "This server has no cut choice yet. Nothing was sent."


def offers(run: Any, name: str) -> bool | None:
    """Whether ``GET /v1/capabilities`` lists ``name``.

    Parameters
    ----------
    run
        Session with ``get_optional(path) -> (status, body)``.
    name
        The capability's field.

    Returns
    -------
    bool | None
        ``None`` when the server could not be asked (no connection, or an error other than a 404).
    """

    try:
        status, body = run.get_optional(CAPABILITIES_PATH)
    except httpx.TransportError:
        return None
    if status == 404:
        return False
    if not 200 <= status < 300 or not isinstance(body, Mapping):
        return None
    return bool(body.get(name))


def edit_limits(run: Any) -> dict[str, Any]:
    """The ``edit_limits`` block of ``GET /v1/capabilities``, each entry checked; empty when nothing valid.

    Parameters
    ----------
    run
        Session with ``get_optional(path) -> (status, body)``.

    Returns
    -------
    dict[str, Any]
        ``direction_line_max`` (positive int), ``line_deliveries`` and
        ``frame_brief_fields`` (non-empty lists of text), each present only when the
        deploy sent it in that shape. ``{}`` when the route does not answer, sends no
        ``edit_limits``, or cannot be reached.
    """

    try:
        status, body = run.get_optional(CAPABILITIES_PATH)
    except httpx.TransportError:
        return {}
    block = (
        body.get("edit_limits")
        if 200 <= status < 300 and isinstance(body, Mapping)
        else None
    )
    if not isinstance(block, Mapping):
        return {}
    limits: dict[str, Any] = {}
    line_max = block.get("direction_line_max")
    if isinstance(line_max, int) and not isinstance(line_max, bool) and line_max > 0:
        limits["direction_line_max"] = line_max
    for key in ("line_deliveries", "frame_brief_fields"):
        names = block.get(key)
        if (
            isinstance(names, list)
            and names
            and all(isinstance(name, str) and name for name in names)
        ):
            limits[key] = list(names)
    return limits


__all__ = [
    "CAPABILITIES_PATH",
    "CAPABILITIES_SCHEMA",
    "CUT_SPEED",
    "NO_CUT_CHOICE",
    "edit_limits",
    "offers",
]
