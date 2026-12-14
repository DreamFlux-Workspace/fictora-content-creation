"""A picture the server replaced is saved again as the next version (Okihai re-cut, drama #2167)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from creation import media_fetch, picture_refresh
from creation import prop_commands as pc
from creation import episode_commands as ec
from creation.picture_refresh import load_sources, record_source
from fake_api import FakeApi, png_bytes

SIGN = "prop_wooden_sign"
OLD = "https://r2.example/cell-aaa.png"
NEW = "https://r2.example/cell-bbb.png"


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []

    def download(
        _client: Any, url: str, directory: Path, stem: str, **_kw: Any
    ) -> Path:
        from creation.ops.folder import next_versioned_path

        urls.append(url)
        target = next_versioned_path(directory, stem, ".png")
        target.write_bytes(png_bytes(len(urls) + 10))
        return target

    monkeypatch.setattr(media_fetch, "download_to_versioned", download)
    return urls


def _serve(api: FakeApi, url: str, superseded: list[str] | None = None) -> None:
    api.spine_doc["props"] = [
        {"prop_id": SIGN, "name": "Wooden Sign", "creator_notes": []}
    ]
    api.spine_doc["media_assets"] = [
        a for a in api.spine_doc["media_assets"] if a["relation_type"] != "prop"
    ] + [
        {
            "relation_type": "prop",
            "relation_id": SIGN,
            "kind": "still",
            "url": url,
            "stale": False,
            "review_state": "approved",
            "superseded_urls": superseded or [],
        }
    ]


def _file(desk: Path, name: str = "object-wooden-sign-ep01-v1.png") -> Path:
    plates = desk / "ep01" / "plates"
    plates.mkdir(parents=True, exist_ok=True)
    path = plates / name
    path.write_bytes(png_bytes(5))
    return path


def test_a_changed_object_url_saves_the_next_version_and_props_shows_it(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    old = _file(desk)
    record_source(desk, old, OLD)
    _serve(api, NEW, [OLD])
    out = io.StringIO()

    rows = pc.run_props(desk, out=out)

    new = desk / "ep01" / "plates" / "object-wooden-sign-ep01-v2.png"
    assert fetched == [NEW]
    assert new.is_file() and old.read_bytes() == png_bytes(5)
    assert rows[0]["file"] == str(new)
    assert f"Wooden Sign: the server's picture changed; saved {new}" in out.getvalue()
    assert load_sources(desk)["ep01/plates/object-wooden-sign-ep01-v2.png"] == NEW


def test_an_unchanged_url_downloads_nothing(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    record_source(desk, _file(desk), OLD)
    _serve(api, OLD)

    pc.run_props(desk, out=io.StringIO())
    ec.run_spine_refresh(desk, out=io.StringIO())

    assert fetched == []


def test_a_desk_without_records_is_left_alone_unless_the_server_lists_older_pictures(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    _file(desk)
    _serve(api, OLD)
    ec.run_spine_refresh(desk, out=io.StringIO())
    assert fetched == [], "no record and nothing superseded: no mass download"

    _serve(api, NEW, [OLD])
    out = io.StringIO()
    ec.run_spine_refresh(desk, out=out)
    assert fetched == [NEW]
    ec.run_spine_refresh(desk, out=io.StringIO())
    assert fetched == [NEW], "recorded now, so the next refresh downloads nothing"


def test_a_changed_cast_plate_url_saves_the_next_version(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    plate = _file(desk, "plate-ep01-1-v1.png")
    record_source(desk, plate, "https://r2.example/old-hana.png")
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_hana":
            asset["url"] = "https://r2.example/hana.png"
    out = io.StringIO()

    ec.run_spine_refresh(desk, out=out)

    assert fetched == ["https://r2.example/hana.png"]
    assert (desk / "ep01" / "plates" / "plate-ep01-1-v2.png").is_file()
    assert "Hana: the server's picture changed" in out.getvalue()


def test_a_failed_download_keeps_the_old_file_and_says_so(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    old = _file(desk)
    record_source(desk, old, OLD)
    _serve(api, NEW)

    def refuse(*_a: Any, **_k: Any) -> Path:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(media_fetch, "download_to_versioned", refuse)
    out = io.StringIO()

    saved = picture_refresh.refresh_changed_pictures(desk, api.spine_doc, out=out)

    assert saved == [] and "not saved" in out.getvalue()
    assert load_sources(desk)["ep01/plates/object-wooden-sign-ep01-v1.png"] == OLD
