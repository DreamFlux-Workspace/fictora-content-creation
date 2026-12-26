"""A name two characters share is never settled by taking the first: the command asks which one, before it sends."""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from cast_story import SAM_LOOK
from conftest import set_phase
from creation import cast_commands as cc
from creation import emotion_commands
from creation import episode_commands as ec
from creation import narrator_cast
from creation.ops.state import load_series
from creation.post.desk import find_cast, one_character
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
    ("cast --look, outfit --cast", lambda spine, who: str(ec.find_card(spine, who)["cast_id"])),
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


def test_a_whole_name_wins_over_a_reading_in_brackets_and_a_shared_reading_asks() -> (
    None
):
    assert find_cast(_cast("Ren (蓮)", "Ren"), "Ren")["cast_id"] == "cast_02"
    with pytest.raises(ValueError, match="Which one do you mean"):
        find_cast(_cast("Ren (蓮)", "Ren (廉)"), "Ren")


def test_a_look_note_takes_a_whole_name_before_someone_elses_first_name() -> None:
    assert ec._look_note_cast_id(_cast("Ren Sato", "Ren"), "Ren") == "cast_02"
    assert ec._look_note_cast_id(_cast("Ren Sato", "Mina"), "Ren") == "cast_01"
    with pytest.raises(ec.CommandStopped, match="Which one do you mean"):
        ec._look_note_cast_id(_cast("Ren Sato", "Ren Mori"), "Ren")


@pytest.mark.parametrize("lookup", [f for _, f in LOOKUPS], ids=[n for n, _ in LOOKUPS])
def test_a_reading_and_someone_elses_first_name_together_ask_which_one(
    lookup: Callable[[Mapping[str, Any], str], str],
) -> None:
    """ "Ren" is Ren (蓮) without the reading and Ren Sato's first name: neither is the whole name."""

    for names in (("Ren (蓮)", "Ren Sato"), ("Ren Sato", "Ren (蓮)")):
        with pytest.raises(
            (ec.CommandStopped, TakeEditStop, ValueError), match="Which one do you mean"
        ):
            lookup(_cast(*names), "Ren")
        assert lookup(_cast(*names), "Ren Sato") == f"cast_{names.index('Ren Sato') + 1:02d}"  # fmt: skip


def test_an_emotion_change_asks_which_one(desk: Path, two_rens: FakeApi) -> None:
    two_rens.routes[("GET", "/v1/spines/sp1/emotions")] = {
        "spine_version": "v1",
        "cast": two_rens.spine_doc["cast"],
    }
    with pytest.raises(ec.CommandStopped, match="Which one do you mean"):
        emotion_commands._Desk(desk).character("Ren")
    assert (
        emotion_commands._Desk(desk).character("cast_ren")["role"] == "Role of cast_ren"
    )


SAM: dict[str, Any] = {
    "episode": 1, "beat": "1", "text": "Last train.", "role": "Guard", "voice_description": "An older man",
    "look": SAM_LOOK, "preview_only": True,
}  # fmt: skip


def test_a_new_character_whose_name_two_people_have_says_what_works(
    desk: Path, two_rens: FakeApi
) -> None:
    with pytest.raises(ec.CommandStopped, match="Which one do you mean") as stopped:
        cc.run_new_character(desk, name="Ren", out=io.StringIO(), **SAM)
    said = str(stopped.value)
    assert "--speaker" in said and "another name" in said
    assert "in place of the name" not in said, "a cast id here only stops again"
    assert _sent(two_rens) == []


def test_a_new_character_never_takes_over_a_renamed_characters_line(
    desk: Path, api: FakeApi
) -> None:
    """Ren was Dev once (their id still says so): a new "Dev" on Ren's beat must not restyle Ren."""

    api.spine_doc["cast"][1].update(cast_id="cast_dev")
    beat = api.spine_doc["beats"][0]
    beat["dialogue_lines"] = [{"line_id": "l1", "cast_id": "cast_dev", "text": "Hi."}]

    with pytest.raises(ec.CommandStopped, match="cast_dev is now called Ren"):
        cc.run_new_character(
            desk, name="Dev", out=io.StringIO(), **{**SAM, "beat": beat["beat_id"]}
        )
    assert _sent(api) == []


def test_a_new_voice_whose_name_two_people_have_says_what_works(
    desk: Path, two_rens: FakeApi
) -> None:
    with pytest.raises(ec.CommandStopped, match="Which one do you mean") as stopped:
        ec.run_line(
            desk, episode=1, add=True, beat="1", text="Last train.", new_voice="Ren", role="Guard",
            voice_description="An older man", out=io.StringIO(),
        )  # fmt: skip
    assert ec.NAME_IN_USE in str(stopped.value)
    assert _sent(two_rens) == []


def test_a_first_name_alone_finds_nobody_where_only_a_note_takes_first_names() -> None:
    with pytest.raises(ec.CommandStopped, match="no character"):
        ec.find_card(_cast("Ren Sato"), "Ren")


@pytest.mark.parametrize("lookup", [f for _, f in LOOKUPS], ids=[n for n, _ in LOOKUPS])
def test_an_old_name_left_in_a_cast_id_asks_and_says_who_that_is_now(
    lookup: Callable[[Mapping[str, Any], str], str],
) -> None:
    spine = {"cast": [{"cast_id": "cast_ren", "name": "Kai"}, {"cast_id": "cast_mina", "name": "Mina"}]}  # fmt: skip

    for typed in ("Ren", "ren"):
        with pytest.raises(
            (ec.CommandStopped, TakeEditStop, ValueError),
            match="cast_ren is now called Kai",
        ) as stopped:
            lookup(spine, typed)
        assert "nothing was sent" in str(stopped.value)
    assert {lookup(spine, who) for who in ("Kai", "cast_ren", "CAST_REN")} == {"cast_ren"}  # fmt: skip


def test_an_id_nobody_has_any_more_is_not_someone_elses_name() -> None:
    with pytest.raises(ValueError, match="no cast member"):
        find_cast({"cast": [{"cast_id": "cast_ren-2", "name": "Ren"}]}, "cast_ren")


def test_a_new_voice_is_refused_a_name_that_is_someones_reading(
    desk: Path, api: FakeApi
) -> None:
    api.spine_doc["cast"][1]["name"] = "Koharu (小春)"
    with pytest.raises(ec.CommandStopped, match="already in the cast, as Koharu"):
        ec.run_line(
            desk, episode=1, add=True, beat="1", text="Last train.", new_voice="Koharu", role="Guard",
            voice_description="An older man", out=io.StringIO(),
        )  # fmt: skip
    assert _sent(api) == []


@pytest.mark.parametrize(
    ("cast_id", "name", "typed"),
    [
        ("cast_dez", "Dez Halloran", "Dez"),
        ("cast_narrator", "The Narrator", "narrator"),
    ],
)
def test_a_name_kept_when_a_surname_or_title_was_added_still_finds_them(
    cast_id: str, name: str, typed: str
) -> None:
    spine = {"cast": [{"cast_id": cast_id, "name": name}]}

    assert one_character(spine, typed) == spine["cast"][0]


def test_a_kept_first_name_that_fits_someone_else_too_still_asks() -> None:
    spine = {
        "cast": [
            {"cast_id": "cast_ren", "name": "Ren Sato"},
            {"cast_id": "cast_ren-2", "name": "Ren Abe"},
        ]
    }

    with pytest.raises(ValueError, match="Which one do you mean"):
        one_character(spine, "Ren")
