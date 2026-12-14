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
    record_source(desk, plate, "https://r2.example/old-hana.png", owner="cast_hana")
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


def test_two_objects_with_the_same_file_name_are_not_refreshed(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    record_source(desk, _file(desk), OLD)
    _serve(api, NEW)
    api.spine_doc["props"].append(
        {"prop_id": "prop_other", "name": "wooden  sign", "creator_notes": []}
    )
    out = io.StringIO()

    ec.run_spine_refresh(desk, out=out)

    assert fetched == []
    assert "shares its file name with another object; not refreshed" in out.getvalue()


def test_a_query_string_change_is_not_a_new_picture(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    record_source(desk, _file(desk), OLD)
    _serve(api, OLD + "?sig=2")

    ec.run_spine_refresh(desk, out=io.StringIO())

    assert fetched == []


def test_at_most_twenty_pictures_are_refreshed_per_run(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    cards, assets = [], []
    for n in range(22):
        cards.append({"prop_id": f"p{n}", "name": f"Thing {n}", "creator_notes": []})
        assets.append(
            {"relation_type": "prop", "relation_id": f"p{n}", "kind": "still",
             "url": f"https://r2.example/new-{n}.png", "stale": False}
        )  # fmt: skip
        record_source(desk, _file(desk, f"object-thing-{n}-ep01-v1.png"), OLD)
    api.spine_doc["props"] = cards
    api.spine_doc["media_assets"] += assets
    out = io.StringIO()

    ec.run_spine_refresh(desk, out=out)

    assert len(fetched) == 20 and "…more changed pictures; run again" in out.getvalue()


def test_an_unwritable_record_is_said_not_swallowed(
    desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (desk / "api").mkdir(exist_ok=True)
    monkeypatch.setattr(
        picture_refresh.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("ro"))
    )
    out = io.StringIO()

    record_source(desk, _file(desk), OLD, out=out)

    assert "could not note where" in out.getvalue()


def test_a_crash_in_the_refresh_never_fails_the_command(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(api, NEW)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise ValueError("odd spine")

    monkeypatch.setattr(picture_refresh, "prop_cards", boom)
    out = io.StringIO()

    ec.run_spine_refresh(desk, out=out)

    assert "pictures not refreshed (odd spine)" in out.getvalue()


def _two_episode_cast(api: FakeApi, desk: Path) -> tuple[Path, Path]:
    api.spine_doc["cast"] = [
        {"cast_id": "cast_hana", "name": "Hana"},
        {"cast_id": "cast_ren", "name": "Ren"},
    ]
    api.spine_doc["media_assets"] = [
        {"relation_type": "cast_card", "relation_id": "cast_hana", "url": "https://r2.example/ann.png"},
        {"relation_type": "cast_card", "relation_id": "cast_ren", "url": "https://r2.example/cy.png"},
    ]  # fmt: skip
    ann = _file(desk, "plate-ep01-1-v1.png")
    cy = desk / "ep02" / "plates" / "plate-ep02-1-v1.png"
    cy.parent.mkdir(parents=True)
    cy.write_bytes(png_bytes(6))
    record_source(desk, ann, "https://r2.example/ann.png", owner="cast_hana")
    record_source(desk, cy, "https://r2.example/cy.png", owner="cast_ren")
    return ann, cy


def _url_of(api: FakeApi, cast_id: str, url: str) -> None:
    for asset in api.spine_doc["media_assets"]:
        if asset["relation_id"] == cast_id:
            asset["url"] = url


def test_a_later_episodes_plate_never_mixes_up_with_the_first_episodes(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    _two_episode_cast(api, desk)

    _url_of(api, "cast_hana", "https://r2.example/ann.png?sig=2")
    ec.run_spine_refresh(desk, out=io.StringIO())
    assert fetched == [], "a query-only change is the same picture"

    _url_of(api, "cast_hana", "https://r2.example/ann-new.png")
    ec.run_spine_refresh(desk, out=io.StringIO())
    assert fetched == ["https://r2.example/ann-new.png"]
    assert (desk / "ep01" / "plates" / "plate-ep01-1-v2.png").is_file()
    assert not (desk / "ep02" / "plates" / "plate-ep02-1-v2.png").exists()

    _url_of(api, "cast_ren", "https://r2.example/cy-new.png")
    ec.run_spine_refresh(desk, out=io.StringIO())
    assert fetched[-1] == "https://r2.example/cy-new.png"
    assert (desk / "ep02" / "plates" / "plate-ep02-1-v2.png").is_file()
    assert not (desk / "ep01" / "plates" / "plate-ep01-1-v3.png").exists()


def test_a_cast_plate_with_no_note_is_never_guessed_in_another_episodes_slot(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    _two_episode_cast(api, desk)
    (desk / "api" / "picture-sources.json").unlink()
    _url_of(api, "cast_ren", "https://r2.example/cy-new.png")
    api.spine_doc["media_assets"][1]["superseded_urls"] = ["https://r2.example/cy.png"]

    out = io.StringIO()
    ec.run_spine_refresh(desk, out=out)

    assert fetched == [], "a plate with no record is never matched to anyone"
    assert (
        "2 cast picture(s) have no record of where they came from; not refreshed "
        "(redraw or rerun plates to record them)"
    ) in out.getvalue()


def test_the_no_record_count_counts_only_slots_whose_newest_file_is_unrecorded(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    _two_episode_cast(api, desk)
    api.spine_doc["cast"].append({"cast_id": "cast_mio", "name": "Mio"})
    api.spine_doc["media_assets"].append(
        {"relation_type": "cast_card", "relation_id": "cast_mio", "url": "https://r2.example/mio.png"}
    )  # fmt: skip
    stray = desk / "ep01" / "plates" / "plate-ep01-2-v1.png"
    stray.write_bytes(png_bytes(9))
    out = io.StringIO()
    ec.run_spine_refresh(desk, out=out)
    assert "1 cast picture(s) have no record" in out.getvalue()
    old = desk / "ep01" / "plates" / "plate-ep01-3-v1.png"
    old.write_bytes(png_bytes(8))
    newer = desk / "ep01" / "plates" / "plate-ep01-3-v2.png"
    newer.write_bytes(png_bytes(8))
    record_source(desk, newer, "https://r2.example/x.png", owner="cast_mio")
    out = io.StringIO()
    ec.run_spine_refresh(desk, out=out)
    assert "1 cast picture(s) have no record" in out.getvalue()
    out = io.StringIO()
    stray.unlink()
    ec.run_spine_refresh(desk, out=out)
    assert "have no record" not in out.getvalue()


def test_two_current_assets_for_one_character_use_the_last_everywhere(
    desk: Path, api: FakeApi, fetched: list[str]
) -> None:
    from creation.desk_media_urls import cast_plate_pairs

    _two_episode_cast(api, desk)
    api.spine_doc["media_assets"].insert(
        0,
        {"relation_type": "cast_card", "relation_id": "cast_hana", "url": "https://r2.example/ann-first.png"},
    )  # fmt: skip
    _url_of(api, "cast_hana", "https://r2.example/ann.png")
    api.spine_doc["media_assets"][0]["url"] = "https://r2.example/ann-first.png"

    assert cast_plate_pairs(api.spine_doc, desk / "ep01" / "api")[0][1] == (
        "https://r2.example/ann.png"
    )
    ec.run_spine_refresh(desk, out=io.StringIO())
    ec.run_spine_refresh(desk, out=io.StringIO())
    assert fetched == [], "the last asset is the current one, so nothing is saved"
