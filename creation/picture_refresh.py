"""Save a picture again when the server's picture for it changed.

The server owns the pictures. The desk only keeps copies, and a copy is current only while the URL
it was saved from is still the server's current URL for that object or character. The URL of each
saved copy is noted in ``api/picture-sources.json`` (a cache index, safe to delete: a desk without
it just saves nothing extra). A changed URL saves the new picture as the next ``-vK`` file and
leaves every older file alone.

A desk saved before this record existed has no URL for its files, so it is never mass-downloaded.
An object picture with no record is found by its name stem and replaced once, only when the server
lists earlier pictures for it (``superseded_urls``); the new file is then recorded. A cast plate is
found only through its record, which names the cast id (``owner``) it was saved for, because plate
numbers differ from one episode to the next and a guess could put one character's picture in
another's slot. A cast plate with no record is never refreshed (one line says how many plate slots have none); redrawing
it or rerunning plates records it. Old entries that are only a URL string count as having no owner.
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


def _load_raw(desk: Path) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(_sources_path(desk).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    rows: dict[str, dict[str, str]] = {}
    for key, value in data.items():
        if isinstance(value, dict) and value.get("url"):
            rows[str(key)] = {k: str(v) for k, v in value.items() if v}
        elif isinstance(value, str):
            rows[str(key)] = {"url": value}
    return rows


def load_sources(desk: Path) -> dict[str, str]:
    """The URL each saved picture came from, by desk-relative file path; empty when none is noted."""

    return {key: row["url"] for key, row in _load_raw(desk).items()}


def record_source(
    desk: Path,
    path: Path,
    url: str,
    *,
    owner: str | None = None,
    out: TextIO | None = None,
) -> None:
    """Note that ``path`` was saved from ``url`` (and for whom, a cast id); a desk that cannot write the note says so and goes without it."""

    rows = _load_raw(desk)
    rows[_key(desk, path)] = {"url": url, **({"owner": owner} if owner else {})}
    target = _sources_path(desk)
    part = target.with_name(f".{target.name}.{uuid.uuid4().hex}.part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        part.write_text(json.dumps(rows, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(part, target)
    except OSError as exc:
        part.unlink(missing_ok=True)
        print(
            f"  !! could not note where {path.name} came from ({exc}); "
            "the next refresh may save it again",
            file=out or sys.stderr,
        )


def _plate_files(desk: Path, cast_id: str) -> list[Path]:
    """The desk's plates noted as this character's; a plate with no note is never matched to anyone."""

    return [
        path
        for key, row in _load_raw(desk).items()
        if row.get("owner") == cast_id and (path := desk / key).is_file()
    ]


def _unrecorded_plate_slots(desk: Path) -> int:
    """How many plate slots (``plate-epNN-i`` in one folder) have an unrecorded newest file.

    A file with no record cannot be tied to a character, so slots are counted, not characters. An
    older file under a newer version of its slot never matters to a refresh and is not counted.
    """

    recorded = set(_load_raw(desk))
    newest: dict[tuple[Path, str], tuple[int, Path]] = {}
    for path in desk.glob("ep[0-9][0-9]/plates/plate-ep*-*-v*.*"):
        match = re.fullmatch(r"(.+)-v(\d+)", path.stem)
        if not path.is_file() or match is None:
            continue
        slot = (path.parent, match[1])
        version = int(match[2])
        if slot not in newest or version > newest[slot][0]:
            newest[slot] = (version, path)
    return sum(1 for _, path in newest.values() if _key(desk, path) not in recorded)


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
    desk: Path,
    fetch: httpx.Client,
    newest: Path,
    url: str,
    name: str,
    out: TextIO,
    owner: str | None,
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
    record_source(desk, path, url, owner=owner, out=out)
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

    jobs: list[tuple[str, list[Path], Mapping[str, Any], str | None]] = []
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
        jobs.append((str(card.get("name") or card["prop_id"]), files, asset, None))
    cast = _assets(spine, "cast_card")
    for row in drawn_cast_rows(dict(spine)):
        asset = cast.get(str(row["cast_id"]))
        if asset is None:
            continue
        files = _plate_files(desk, str(row["cast_id"]))
        jobs.append(
            (str(row.get("name") or row["cast_id"]), files, asset, str(row["cast_id"]))
        )
    if unnoted := _unrecorded_plate_slots(desk):
        print(
            f"{unnoted} cast picture(s) have no record of where they came from; not refreshed "
            "(redraw or rerun plates to record them)",
            file=out,
        )
    saved: list[Path] = []
    fetch: httpx.Client | None = None
    try:
        for name, files, asset, owner in jobs:
            newest = _newest(files)
            url = str(asset["url"])
            if newest is None or not _changed(desk, newest, url, asset):
                continue
            if len(saved) >= MAX_PER_RUN:
                print("…more changed pictures; run again", file=out)
                break
            fetch = fetch or httpx.Client(timeout=120.0)
            if (
                path := _save_next(desk, fetch, newest, url, name, out, owner)
            ) is not None:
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
