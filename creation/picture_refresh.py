"""Save a picture again when the server's picture for it changed.

The server owns the pictures. The desk only keeps copies, and a copy is current only while the URL
it was saved from is still the server's current URL for that object or character. The URL of each
saved copy is noted in ``api/picture-sources.json`` (a cache index, safe to delete: a desk without
it just saves nothing extra). A changed URL saves the new picture as the next ``-vK`` file and
leaves every older file alone.

A desk saved before this record existed has no URL for its files, so it is never mass-downloaded:
such a file is replaced only when the server lists earlier pictures for that object
(``superseded_urls``), once, and the new file is then recorded.
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

import httpx

from creation import media_fetch
from creation.desk_media_urls import drawn_cast_rows
from creation.story_objects import object_slug, prop_cards

SOURCES_FILE = ("api", "picture-sources.json")
MAX_PER_RUN = 20


def _same_url(a: str, b: str) -> bool:
    """Two picture URLs are the same picture when they differ only by a query string."""

    return urlsplit(a)._replace(query="", fragment="") == urlsplit(b)._replace(
        query="", fragment=""
    )


def _sources_path(desk: Path) -> Path:
    return desk.joinpath(*SOURCES_FILE)


def _key(desk: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(desk.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def load_sources(desk: Path) -> dict[str, str]:
    """The URL each saved picture came from, by desk-relative file path; empty when none is noted."""

    try:
        data = json.loads(_sources_path(desk).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def record_source(
    desk: Path, path: Path, url: str, *, out: TextIO | None = None
) -> None:
    """Note that ``path`` was saved from ``url``; a desk that cannot write the note says so once and goes without it."""

    sources = load_sources(desk)
    sources[_key(desk, path)] = url
    target = _sources_path(desk)
    part = target.with_name(f".{target.name}.{uuid.uuid4().hex}.part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        part.write_text(json.dumps(sources, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(part, target)
    except OSError as exc:
        part.unlink(missing_ok=True)
        print(
            f"  !! could not note where {path.name} came from ({exc}); "
            "the next refresh may save it again",
            file=out or sys.stderr,
        )


def _newest(files: list[Path]) -> Path | None:
    return max(files, key=lambda p: (p.stat().st_mtime_ns, p.name), default=None)


def _superseded(asset: Mapping[str, Any] | None) -> set[str]:
    if asset is None:
        return set()
    return {str(u) for u in asset.get("superseded_urls") or [] if u}


def _changed(
    desk: Path, newest: Path, url: str, asset: Mapping[str, Any] | None
) -> bool:
    noted = load_sources(desk).get(_key(desk, newest))
    if noted is not None:
        return not _same_url(noted, url)
    return bool(_superseded(asset))


def _save_next(
    desk: Path, fetch: httpx.Client, newest: Path, url: str, name: str, out: TextIO
) -> Path | None:
    stem = re.sub(r"-v\d+$", "", newest.stem)
    try:
        path = media_fetch.download_to_versioned(fetch, url, newest.parent, stem)
    except (httpx.HTTPError, OSError) as exc:
        print(
            f"  !! {name}: the server's picture changed, but it was not saved ({exc}); "
            "run this again, the old file is kept",
            file=out,
        )
        return None
    record_source(desk, path, url, out=out)
    print(f"{name}: the server's picture changed; saved {path}", file=out)
    return path


def _assets(spine: Mapping[str, Any], relation: str) -> dict[str, Mapping[str, Any]]:
    found: dict[str, Mapping[str, Any]] = {}
    for asset in spine.get("media_assets") or []:
        if (
            isinstance(asset, Mapping)
            and asset.get("relation_type") == relation
            and asset.get("kind", "still") == "still"
            and asset.get("url")
            and not asset.get("stale")
        ):
            found[str(asset.get("relation_id"))] = asset
    return found


def _refresh(desk: Path, spine: Mapping[str, Any], out: TextIO) -> list[Path]:
    """Save the next version of each object picture and cast plate the server has replaced since it was saved.

    Only a picture already on the desk is considered; a picture the desk never had is saved by the
    plates and boards steps. A picture that cannot be saved is noted and skipped (the old file stays).

    Parameters
    ----------
    desk
        Series desk.
    spine
        Spine JSON just read from the server.
    out
        Text stream for the one line per refreshed picture.

    Returns
    -------
    list[Path]
        The new files.
    """

    jobs: list[tuple[str, list[Path], Mapping[str, Any]]] = []
    props = _assets(spine, "prop")
    cards = prop_cards(spine)
    stems = [object_slug(card) for card in cards]
    for card, slug in zip(cards, stems):
        asset = props.get(str(card["prop_id"]))
        if asset is None:
            continue
        if stems.count(slug) > 1:
            print(
                f"{card.get('name') or card['prop_id']}: shares its file name with "
                "another object; not refreshed",
                file=out,
            )
            continue
        stem = glob.escape(slug)
        files = [
            p
            for p in desk.glob(f"ep[0-9][0-9]/plates/{stem}-ep[0-9][0-9]-v*.*")
            if p.is_file()
        ]
        jobs.append((str(card.get("name") or card["prop_id"]), files, asset))
    cast = _assets(spine, "cast_card")
    for index, row in enumerate(drawn_cast_rows(dict(spine)), start=1):
        asset = cast.get(str(row["cast_id"]))
        if asset is None:
            continue
        files = [
            p
            for p in desk.glob(f"ep[0-9][0-9]/plates/plate-ep[0-9][0-9]-{index}-v*.*")
            if p.is_file()
        ]
        jobs.append((str(row.get("name") or row["cast_id"]), files, asset))
    saved: list[Path] = []
    fetch: httpx.Client | None = None
    try:
        for name, files, asset in jobs:
            newest = _newest(files)
            url = str(asset["url"])
            if newest is None or not _changed(desk, newest, url, asset):
                continue
            if len(saved) >= MAX_PER_RUN:
                print("…more changed pictures; run again", file=out)
                break
            fetch = fetch or httpx.Client(timeout=120.0)
            if (path := _save_next(desk, fetch, newest, url, name, out)) is not None:
                saved.append(path)
    finally:
        if fetch is not None:
            fetch.close()
    return saved


def refresh_changed_pictures(
    desk: Path, spine: Mapping[str, Any], *, out: TextIO | None = None
) -> list[Path]:
    """Save the next version of each object picture and cast plate the server has replaced since it was saved.

    Only a picture already on the desk is considered; a picture the desk never had is saved by the
    plates and boards steps. A picture that cannot be saved is noted and skipped (the old file
    stays), at most 20 per run. This never fails its caller: any other trouble is one printed line.

    Parameters
    ----------
    desk
        Series desk.
    spine
        Spine JSON just read from the server.
    out
        Text stream for the one line per refreshed picture.

    Returns
    -------
    list[Path]
        The new files.
    """

    out = out or sys.stdout
    try:
        return _refresh(desk, spine, out)
    except Exception as exc:  # noqa: BLE001 - an optional refresh must never fail a command
        print(
            f"  !! pictures not refreshed ({exc}); the desk's files are unchanged",
            file=out,
        )
        return []
