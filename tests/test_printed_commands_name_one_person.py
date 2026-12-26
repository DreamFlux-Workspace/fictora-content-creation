"""A command the kit prints to run next finds the person it is about, also where two people have the name."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pytest
from fake_api import FakeApi, spine_fixture
from test_outfit_commands import GOWN, _drawn, _serve, _with_gown
from cast_story import _story

from creation import cast_commands as cc
from creation import episode_commands as ec
from creation import narrator_cast, new_cast
from creation import outfit_commands as oc
from creation.plate_traits_print import plate_traits_text
from creation.post.desk import find_cast
from creation.stranded_voice import explain_film_refusal, stranded_preflight

FLAG = re.compile(
    r"--(?:cast|name|speaker|narrator-heard-only|narrator-on-screen) ([\"'])(.+?)\1"
)


def _named_in(text: str) -> set[str]:
    return {who for _, who in FLAG.findall(text)}


def _two(name: str, **card: Any) -> dict[str, Any]:
    spine = spine_fixture()
    spine["cast"] = [
        {"cast_id": "cast_01", "name": name, **card},
        {"cast_id": "cast_02", "name": name},
    ]
    return spine


@pytest.mark.parametrize("shared", [True, False], ids=["two-hanas", "one-hana"])
def test_an_outfit_command(desk: Path, api: FakeApi, shared: bool) -> None:
    spine = _drawn(_with_gown(_story(approved=True)))
    if shared:
        spine["cast"][1]["name"] = "Hana"
    _serve(api, spine)
    out = io.StringIO()

    oc.run_outfit_add(desk, cast="cast_hana", label="black gown", look=GOWN, out=out)
    with pytest.raises(ec.CommandStopped) as stopped:
        oc.run_outfit_wear(desk, cast="cast_hana", label="red dress", episodes="1", out=out)  # fmt: skip

    assert _named_in(out.getvalue() + str(stopped.value)) == {
        "cast_hana" if shared else "Hana"
    }


def test_the_commands_that_draw_or_give_a_line() -> None:
    conflict = {"trait": "age", "card_says": "70s", "plate_shows": "30s", "takes_use": "card"}  # fmt: skip
    spine = _two("Hana", observed_traits={"conflicts": [conflict]})
    refusal = "HTTP 422: spine_reuse_invalid: cast.cast_01.visual_brief is required"
    stranded = _two("Hana")
    stranded["beats"] = stranded["frames"] = []
    said = {
        "next plate": cc.plate_next_step(Path("D"), spine, spine["cast"][0]),
        "plate check": plate_traits_text(spine),
        "no picture": new_cast.cast_stop_message(
            new_cast.cast_without_pictures(spine, ["cast_01"]), {}, spine=spine, desk="D"
        ),
        "film refusal": explain_film_refusal(refusal, spine) or "",
        "film preflight": "\n".join(
            stranded_preflight(stranded, unit="ep01", desk="D", episode=1)
        ),
    }  # fmt: skip
    assert {what: _named_in(text) for what, text in said.items()} == dict.fromkeys(
        said, {"cast_01"}
    )


def test_the_narrator_question(desk: Path, api: FakeApi) -> None:
    spine = _two("Narrator")
    with pytest.raises(narrator_cast.NarratorQuestionOpen) as stopped:
        narrator_cast.settle_narrators(desk, api, spine, ask=None, rerun="step")
    assert _named_in(str(stopped.value)) == {"cast_01", "cast_02"}


def test_removing_a_heard_only_characters_last_line(desk: Path, api: FakeApi) -> None:
    spine = api.spine_doc
    spine["cast"] += [
        {"cast_id": "cast_v1", "name": "Voice", "voice_brief": {"provider_voice": "Aria"}},
        {"cast_id": "cast_v2", "name": "Voice", "visual_brief": {"face": "round"}},
    ]  # fmt: skip
    line = {"line_id": "l9", "cast_id": "cast_v1", "text": "Hi.", "off_screen": True}
    spine["beats"][0]["dialogue_lines"] = [line]

    with pytest.raises(ec.CommandStopped, match="no lines") as stopped:
        ec.run_line(desk, episode=1, remove="l9", out=io.StringIO())
    (who,) = _named_in(str(stopped.value))
    assert find_cast(spine, who)["cast_id"] == "cast_v1"
