"""What the deploy's ``GET /v1/capabilities`` says: its route, schema and edit limits."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

#: The route that lists the deploy's capabilities.
CAPABILITIES_PATH = "/v1/capabilities"
#: The ``schema_version`` the kit reads.
CAPABILITIES_SCHEMA = "fictora.drama-capabilities.v1"


def edit_limits(run: Any) -> dict[str, Any] | None:
    """The ``edit_limits`` block of ``GET /v1/capabilities``, each entry checked, or ``None``.

    Parameters
    ----------
    run
        Session with ``get_optional(path) -> (status, body)``.

    Returns
    -------
    dict[str, Any] | None
        ``direction_line_max`` (positive int), ``line_deliveries`` and
        ``frame_brief_fields`` (non-empty lists of text), each present only when the
        deploy sent it in that shape. ``None`` when the route does not answer, or
        sends no ``edit_limits`` (an older deploy), or cannot be reached: the caller's own defaults hold.
    """

    try:
        status, body = run.get_optional(CAPABILITIES_PATH)
    except httpx.TransportError:
        return None
    block = (
        body.get("edit_limits")
        if 200 <= status < 300 and isinstance(body, Mapping)
        else None
    )
    if not isinstance(block, Mapping):
        return None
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
    return limits or None


__all__ = ["CAPABILITIES_PATH", "CAPABILITIES_SCHEMA", "edit_limits"]
