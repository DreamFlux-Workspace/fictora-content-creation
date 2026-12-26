"""A name two characters share is never settled by taking the first: the command asks which one, before it sends."""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from conftest import set_phase
from creation import cast_commands as cc
from creation import episode_commands as ec
from creation import narrator_cast
from creation.ops.state import load_series
from creation.post.desk import find_cast
from creation.post.take_edit import TakeEditStop, parse_voice
from fake_api import FakeApi

TWO_RENS: dict[str, Any] = {
    "spine_id": "sp1",
    "spine_version": "v1",
    "cast": [
        {"cast_id": "cast_ren", "name": "Ren", "role": "The night cook"},
        {"cast_id": "cast_mina", "name": "Mina", "role": "The new waitress"},
        {"cast_id": "cast_ren-2", "name": "Ren", "role": "The landlord's son"},
    ],
}
WHICH = (
    "2 characters match 'Ren', and nothing was sent for them. Which one do you mean?\n"
    "  cast_ren: Ren, The night cook\n"
    "  cast_ren-2: Ren, The landlord's son\n"
    "Run the command again with the cast id in place of the name, for example cast_ren."
)


def _take_voice(spine: Mapping[str, Any], who: str) -> str:
    return str(parse_voice(who, desk=Path("."), spine=spine)[1][0])


LOOKUPS: list[tuple[str, Callable[[Mapping[str, Any], str], str]]] = [
    ("line --speaker", ec.resolve_speaker),
    ("cast --look", lambda spine, who: str(cc.find_card(spine, who)["cast_id"])),
    ("outfit --cast", lambda spine, who: str(cc.exit_card(spine, who)["cast_id"])),
    ("voice --cast", lambda spine, who: str(find_cast(spine, who)["cast_id"])),
    ("edit-take --voice", _take_voice),
    ("look-note --on", ec._look_note_cast_id),
    ("--narrator-heard-only", lambda spine, who: str(narrator_cast._find(spine, who)["cast_id"])),
]  # fmt: skip


@pytest.mark.parametrize("lookup", [f for _, f in LOOKUPS], ids=[n for n, _ in LOOKUPS])
def test_a_shared_name_asks_which_one_and_the_cast_id_picks_them(
    lookup: Callable[[Mapping[str, Any], str], str],
) -> None:
    with pytest.raises((ec.CommandStopped, TakeEditStop, ValueError)) as stopped:
        lookup(TWO_RENS, "Ren")

    assert WHICH in str(stopped.value)
    assert lookup(TWO_RENS, "cast_ren-2") == "cast_ren-2"
    assert lookup(TWO_RENS, "Mina") == "cast_mina"


@pytest.fixture
def two_rens(desk: Path, api: FakeApi) -> FakeApi:
    set_phase(desk, "wait_plates")
    for card in api.spine_doc["cast"]:
        card.update(name="Ren", role=f"Role of {card['cast_id']}")
    return api


def _sent(api: FakeApi) -> list[Any]:
    return [call for call in api.calls if call[0] != "GET"]


def test_redraw_plate_draws_nobody_until_told_which_one(
    desk: Path, two_rens: FakeApi
) -> None:
    with pytest.raises(ec.CommandStopped, match="Which one do you mean") as stopped:
        ec.run_redraw_plate_with_note(desk, cast="Ren", note="older", out=io.StringIO())

    assert "cast_hana: Ren, Role of cast_hana" in str(stopped.value)
    assert "cast_ren: Ren, Role of cast_ren" in str(stopped.value)
    assert _sent(two_rens) == []
    assert load_series(desk).spend_log == []


def test_redraw_plate_by_cast_id_draws_that_one_of_two_with_the_same_name(
    desk: Path, two_rens: FakeApi
) -> None:
    def redraw(*_: Any) -> dict[str, Any]:
        for asset in two_rens.spine_doc["media_assets"]:
            if asset.get("relation_id") == "cast_ren":
                asset["url"] = "https://r2.example/ren-v2.png"
        return {"job_id": "job_2"}

    base = "/v1/spines/sp1/cast/cast_ren"
    two_rens.routes[("POST", f"{base}/notes")] = lambda *_: {
        "spine": two_rens.spine_doc
    }
    two_rens.routes[("POST", f"{base}/regenerate")] = redraw
    two_rens.jobs["job_2"] = {"job_id": "job_2", "status": "completed"}

    ec.run_redraw_plate_with_note(
        desk, cast="cast_ren", note="older", out=io.StringIO()
    )

    assert [e.unit for e in load_series(desk).spend_log] == [
        "plate-note-redraw:cast_ren"
    ]


def test_removing_a_note_or_adding_a_thought_asks_which_one(
    desk: Path, two_rens: FakeApi
) -> None:
    with pytest.raises(ec.CommandStopped, match="Which one do you mean"):
        ec.run_plate_note(desk, cast="Ren", remove="1", out=io.StringIO())
    with pytest.raises(ec.CommandStopped, match="Which one do you mean"):
        ec.run_inner_voice(
            desk, episode=1, cast="Ren", text="Not him.", at=2.0, out=io.StringIO()
        )
    assert _sent(two_rens) == []


def _cast(*names: str) -> dict[str, Any]:
    return {
        "cast": [
            {"cast_id": f"cast_{n:02d}", "name": name, "role": "Cook"}
            for n, name in enumerate(names, start=1)
        ]
    }


@pytest.mark.parametrize("names", [("花子", "小春"), ("하준", "서연")])
def test_a_japanese_or_korean_name_finds_that_character_and_nobody_else(
    names: tuple[str, str],
) -> None:
    spine = _cast(*names)

    assert find_cast(spine, names[1])["cast_id"] == "cast_02"
    with pytest.raises(ValueError, match="no cast member"):
        find_cast(spine, "太郎")


def test_a_whole_name_wins_over_a_reading_in_brackets_and_a_shared_reading_asks() -> (
    None
):
    assert find_cast(_cast("Ren (蓮)", "Ren"), "Ren")["cast_id"] == "cast_02"
    with pytest.raises(ValueError, match="Which one do you mean"):
        find_cast(_cast("Ren (蓮)", "Ren (廉)"), "Ren")
