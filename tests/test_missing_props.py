from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from creation import missing_props as mp
from creation.cli_produce import main as produce_main
from creation.episode_commands import CommandStopped
from fake_api import FakeApi

MISSING = "/v1/spines/sp1/story-objects/missing"
ADD = "/v1/spines/sp1/story-objects/add"
UMBRELLA = "Mio's broken umbrella"


def _missing(*objects: dict[str, Any]) -> dict[str, Any]:
    return {"spine_version": "sha256:v1", "objects": list(objects)}


def _object(name: str, **over: Any) -> dict[str, Any]:
    return {
        "name": name,
        "look": "her long navy umbrella with a curved J handle",
        "first_episode_ordinal": 1,
        "boards_naming": 22,
        "lines_reaching_picture": 22,
        **over,
    }


def _refusal(status: int, code: str) -> tuple[int, dict[str, Any]]:
    return status, {"error": {"code": code, "message": code, "details": {}}}


def test_missing_prints_each_object_the_server_lists_and_sends_only_a_read(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("GET", MISSING)] = _missing(
        _object(UMBRELLA),
        _object(
            "new navy umbrella",
            first_episode_ordinal=None,
            boards_naming=0,
            lines_reaching_picture=0,
        ),
    )
    out = io.StringIO()

    objects = mp.run_missing_props(desk, out=out)

    said = out.getvalue()
    assert [item["name"] for item in objects] == [UMBRELLA, "new navy umbrella"]
    assert (
        f"{UMBRELLA}  first ep: 1  boards naming it: 22  lines a picture reaches: 22"
        in said
    )
    assert "new navy umbrella  first ep: on no board yet  boards naming it: 0" in said
    assert "look: her long navy umbrella" in said
    assert [(m, p) for m, p, *_ in api.calls] == [("GET", MISSING)]


def test_missing_with_nothing_to_add_says_so(desk: Path, api: FakeApi) -> None:
    api.routes[("GET", MISSING)] = _missing()
    out = io.StringIO()

    assert mp.run_missing_props(desk, out=out) == []
    assert "Nothing to add" in out.getvalue()


def test_add_sends_the_named_objects_under_a_key_and_prints_each_outcome(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("POST", ADD)] = (
        200,
        {
            "spine_version": "sha256:v2",
            "results": [
                {
                    "name": UMBRELLA,
                    "outcome": "added",
                    "prop_id": "prop_mio_s_broken_umbrella",
                },
                {
                    "name": "new navy umbrella",
                    "outcome": "already_recorded",
                    "prop_id": "prop_new_navy_umbrella",
                },
                {"name": "closet", "outcome": "not_listed", "prop_id": None},
            ],
            "added_pictures_owed": 1,
            "pictures_owed": 5,
            "draw_cost_usd": 0.3,
        },
    )
    out = io.StringIO()

    mp.run_add_props(desk, [UMBRELLA, "new navy umbrella", "closet"], out=out)

    ((method, path, body, key),) = api.calls
    assert (method, path, body) == (
        "POST",
        ADD,
        {"names": [UMBRELLA, "new navy umbrella", "closet"]},
    )
    assert key
    said = out.getvalue()
    assert f"{UMBRELLA} (prop_mio_s_broken_umbrella): added" in said
    assert "new navy umbrella (prop_new_navy_umbrella): already on the story" in said
    assert "closet: not in the brief's missing list" in said
    assert (
        "1 new object picture(s) owed; 5 owed in the story now (drawing them costs about $0.30 in all)"
        in said
    )
    assert "Nothing was drawn or paid" in said


def test_the_add_says_how_many_sheets_the_total_covers(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("POST", ADD)] = (
        200,
        {
            "results": [],
            "added_pictures_owed": 10,
            "pictures_owed": 10,
            "sheets": 1,
            "draw_cost_usd": 0.3,
        },
    )
    out = io.StringIO()

    mp.run_add_props(desk, [UMBRELLA], out=out)

    assert (
        "10 owed in the story now (drawing them costs about $0.30 in all; "
        "1 sheet(s) draw several of them as one picture)"
    ) in out.getvalue()


def test_the_same_names_send_the_same_key(desk: Path, api: FakeApi) -> None:
    api.routes[("POST", ADD)] = (
        200,
        {"results": [], "added_pictures_owed": 0, "pictures_owed": 0},
    )

    mp.run_add_props(desk, [UMBRELLA], out=io.StringIO())
    mp.run_add_props(desk, [UMBRELLA.upper()], out=io.StringIO())
    mp.run_add_props(desk, ["new navy umbrella"], out=io.StringIO())

    first, again, other = (key for *_, key in api.calls)
    assert first == again != other


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (_refusal(403, "operator_only"), "for operators only"),
        (_refusal(404, "spine_not_found"), "no such story for this desk's session"),
        ((404, {"detail": "Not Found"}), "needs the server update"),
        (_refusal(409, "spine_version_conflict"), "the story changed meanwhile"),
        (_refusal(422, "validation_error"), "HTTP 422 validation_error"),
    ],
)
def test_a_refused_add_says_why_and_changes_nothing(
    desk: Path, api: FakeApi, answer: tuple[int, Any], says: str
) -> None:
    api.routes[("POST", ADD)] = answer

    with pytest.raises(CommandStopped, match=says):
        mp.run_add_props(desk, [UMBRELLA], out=io.StringIO())


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (_refusal(403, "operator_only"), "for operators only"),
        (_refusal(404, "spine_not_found"), "no such story for this desk's session"),
    ],
)
def test_a_refused_missing_list_says_why(
    desk: Path, api: FakeApi, answer: tuple[int, Any], says: str
) -> None:
    api.routes[("GET", MISSING)] = answer

    with pytest.raises(CommandStopped, match=says):
        mp.run_missing_props(desk, out=io.StringIO())


def test_the_cli_reaches_both_calls_and_plain_props_still_lists(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", MISSING)] = _missing(_object(UMBRELLA))
    api.routes[("POST", ADD)] = (
        200,
        {"results": [], "added_pictures_owed": 0, "pictures_owed": 0},
    )

    assert produce_main(["props", "--desk", str(desk), "--missing"]) == 0
    assert (
        produce_main(
            ["props", "--desk", str(desk), "--add", UMBRELLA, "new navy umbrella"]
        )
        == 0
    )
    assert produce_main(["props", "--desk", str(desk)]) == 0

    assert [(m, p) for m, p, *_ in api.calls] == [
        ("GET", MISSING),
        ("POST", ADD),
        ("GET", "/v1/spines/sp1"),
    ]
    assert api.posted(ADD) == [{"names": [UMBRELLA, "new navy umbrella"]}]
    assert UMBRELLA in capsys.readouterr().out
