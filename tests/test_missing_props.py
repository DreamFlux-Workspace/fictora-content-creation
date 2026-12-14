from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import set_phase
from creation import episode_commands, orchestrate
from creation import missing_props as mp
from creation.cli_produce import main as produce_main
from creation.episode_commands import CommandStopped
from creation.harness.http_util import ApiRefused
from creation.prop_commands import StoryChanged
from creation.ops.floor import init_series_desk
from creation.ops.folder import next_versioned_path
from creation.ops.state import load_series
from creation.production_state import (
    ensure_production,
    load_production,
    save_production,
)
from creation.story_objects import owed_digest
from fake_api import FakeApi, api_refused, png_bytes, spine_fixture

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


# --- backdate and late records ---------------------------------------------------------------

BACKDATE = "/v1/spines/sp1/story-objects/backdate"


def test_missing_prints_each_late_record_with_the_backdate_command(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("GET", MISSING)] = {
        **_missing(),
        "late_records": [
            {
                "name": "red scarf",
                "prop_id": "prop_red_scarf",
                "recorded_from": 3,
                "first_named_on": 1,
                "boards_naming": 7,
            }
        ],
    }
    out = io.StringIO()

    mp.run_missing_props(desk, out=out)

    assert (
        "red scarf: recorded from episode 3 but first on episode 1's boards (7 boards): "
        'back-date it with props --backdate "red scarf"'
    ) in out.getvalue()


def test_backdate_sends_the_names_under_a_key_and_prints_each_outcome(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("POST", BACKDATE)] = (
        200,
        {
            "spine_version": "sha256:v3",
            "results": [
                {
                    "name": "red scarf",
                    "outcome": "backdated",
                    "prop_id": "prop_red_scarf",
                    "recorded_from": 3,
                    "now_from": 1,
                },
                {
                    "name": "ring",
                    "outcome": "already_first",
                    "prop_id": "prop_ring",
                    "recorded_from": 1,
                    "now_from": 1,
                },
                {"name": "kite", "outcome": "not_recorded"},
                {"name": "spoon", "outcome": "not_listed"},
                {"name": "closet", "outcome": "place"},
            ],
        },
    )

    assert (
        produce_main(
            [
                "props",
                "--desk",
                str(desk),
                "--backdate",
                "red scarf",
                "ring",
                "kite",
                "spoon",
                "closet",
            ]
        )
        == 0
    )

    ((method, path, body, key),) = api.calls
    assert (method, path, body) == (
        "POST",
        BACKDATE,
        {"names": ["red scarf", "ring", "kite", "spoon", "closet"]},
    )
    assert key
    said = capsys.readouterr().out
    assert "red scarf (prop_red_scarf): backdated: now from episode 1 (was 3)" in said
    assert "ring (prop_ring): already starts on the first episode" in said
    assert "kite: has no record on the story" in said
    assert "spoon: is not an object the brief lists" in said
    assert "closet: is a place, not an object" in said


def test_a_refused_backdate_says_why(desk: Path, api: FakeApi) -> None:
    api.routes[("POST", BACKDATE)] = _refusal(409, "spine_version_conflict")

    with pytest.raises(CommandStopped, match="the story changed meanwhile"):
        mp.run_backdate_props(desk, ["red scarf"], out=io.StringIO())


# --- draw-props ------------------------------------------------------------------------------

ENROL = "/v1/spines/sp1/cast/enrol"
OWED = [("prop_umbrella", "Umbrella"), ("prop_ring", "Ring")]


def _owed_story(api: FakeApi, *, cost: Any = 0.3) -> dict[str, int]:
    """A story owing two object pictures; enrol draws them; the report gives the server's price."""

    api.spine_doc["props"] = [
        {"prop_id": pid, "name": name, "object_kind": "thing", "creator_notes": []}
        for pid, name in OWED
    ]
    report: dict[str, Any] = {**_missing(), "pictures_owed": len(OWED)}
    if cost is not None:
        report["draw_cost_usd"] = cost
    api.routes[("GET", MISSING)] = report
    count = {"enrol": 0}

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        count["enrol"] += 1
        job = f"job_props_{count['enrol']}"
        api.jobs[job] = {"job_id": job, "status": "completed"}
        for pid, _ in OWED:
            api.spine_doc["media_assets"].append(
                {
                    "relation_type": "prop",
                    "relation_id": pid,
                    "kind": "still",
                    "url": f"https://r2.example/{pid}.png",
                    "source_job_id": f"job_prop_{pid}_{count['enrol']}",
                    "stale": False,
                    "review_state": "pending",
                }
            )
        return {"job_id": job}

    api.routes[("POST", ENROL)] = enrol
    return count


def _download_stub(
    _client: Any, _url: str, directory: Path, stem: str, **_kw: Any
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = next_versioned_path(directory, stem, ".png")
    target.write_bytes(png_bytes())
    return target


def _enrol_keys(api: FakeApi) -> list[str | None]:
    return [k for m, p, _b, k in api.calls if m == "POST" and p == ENROL]


def test_draw_props_prices_first_from_the_server_and_sends_nothing(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    out = io.StringIO()

    assert mp.run_draw_props(desk, out=out) == []

    said = out.getvalue()
    assert "2 object picture(s) owed; drawing them costs about $0.30 in all." in said
    assert "Nothing was drawn. Run again with --confirm-spend to draw." in said
    assert "Objects: Umbrella, Ring" in said
    assert api.posted(ENROL) == []
    assert load_series(desk).spend_log == []


def test_draw_props_with_the_yes_draws_under_its_own_key_and_books_the_server_price(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "wait_board")
    count = _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())
    out = io.StringIO()

    paths = mp.run_draw_props(desk, confirm_spend=True, out=out)

    said = out.getvalue()
    assert said.count("drawing them costs about $0.30 in all.") == 1, (
        "priced again before sending"
    )
    assert count["enrol"] == 1
    prefix = load_production(desk).idempotency_prefix
    assert _enrol_keys(api) == [
        f"{prefix}-props-owed-{owed_digest([pid for pid, _ in OWED])}-a1"
    ]
    assert sorted(p.name for p in paths) == [
        "object-ring-ep01-v1.png",
        "object-umbrella-ep01-v1.png",
    ]
    assert [(e.unit, round(e.usd, 2)) for e in load_series(desk).spend_log] == [
        ("object-picture:prop_umbrella", 0.15),
        ("object-picture:prop_ring", 0.15),
    ]
    assert load_production(desk).phase == "wait_board", "the step is never moved"
    assert "--gate plates --again" in said


def test_draw_props_runs_on_the_story_whatever_episode_the_desk_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = init_series_desk(tmp_path / "two", "Okihai", band="15s", episode_count=2)
    state = ensure_production(
        desk,
        prompt="A parcel left at the door.",
        preset_id="modern-romance",
        preset_version="2",
    )
    state.spine_id = "sp1"
    state.episode_ordinal = 2
    state.phase = "wait_script"
    save_production(desk, state)
    api = FakeApi(desk / "ep02" / "api", spine=spine_fixture())
    monkeypatch.setattr(orchestrate, "_open_run", lambda _desk, _state: api)
    monkeypatch.setattr(episode_commands, "_open_run", lambda _desk, _state: api)
    monkeypatch.setattr(orchestrate, "download_to_versioned", _download_stub)
    _owed_story(api)

    mp.run_draw_props(desk, out=io.StringIO())
    paths = mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert {p.name for p in paths} == {
        "object-ring-ep02-v1.png",
        "object-umbrella-ep02-v1.png",
    }
    assert load_production(desk).phase == "wait_script", (
        "the script gate is left as it was"
    )


def test_draw_props_with_nothing_owed_says_so_and_stops(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("GET", MISSING)] = {
        **_missing(),
        "pictures_owed": 0,
        "draw_cost_usd": 0.0,
    }
    out = io.StringIO()

    assert mp.run_draw_props(desk, confirm_spend=True, out=out) == []

    assert "No object pictures are owed" in out.getvalue()
    assert api.posted(ENROL) == []


@pytest.mark.parametrize(
    ("cost", "max_usd", "says"),
    [
        (None, 1.00, "gave no usable price"),
        ("0.30", 1.00, "gave no usable price"),
        (float("nan"), 1.00, "gave no usable price"),
        (-0.30, 1.00, "gave no usable price"),
        (3.00, 1.00, r"\$3\.00, over the \$1\.00 cap"),
    ],
)
def test_draw_props_refuses_a_yes_to_a_missing_or_too_high_price(
    desk: Path, api: FakeApi, cost: Any, max_usd: float, says: str
) -> None:
    _owed_story(api, cost=cost)
    asked = io.StringIO()
    mp.run_draw_props(desk, max_usd=max_usd, out=asked)
    assert "A yes cannot draw this yet" in asked.getvalue()

    with pytest.raises(CommandStopped, match=f"did NOT draw: .*{says}"):
        mp.run_draw_props(desk, confirm_spend=True, max_usd=max_usd, out=io.StringIO())

    assert api.posted(ENROL) == []


def test_a_raised_cap_lets_a_known_higher_price_through(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _owed_story(api, cost=3.00)

    assert produce_main(["draw-props", "--desk", str(desk), "--max-usd", "5"]) == 0
    assert (
        produce_main(
            ["draw-props", "--desk", str(desk), "--max-usd", "5", "--confirm-spend"]
        )
        == 0
    )

    assert len(api.posted(ENROL)) == 1
    assert "costs about $3.00 in all" in capsys.readouterr().out


def test_draw_props_without_a_shown_price_sends_nothing(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)

    with pytest.raises(CommandStopped, match="no price was shown"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert api.posted(ENROL) == []


def test_draw_props_refuses_while_cast_pictures_are_owed_too(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_ren":
            asset["stale"] = True
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(CommandStopped, match="also owes 1 cast picture"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert api.posted(ENROL) == []


def _owes_portrait(api: FakeApi, *, first: int | None) -> None:
    entry: dict[str, Any] = {
        "cast_id": "cast_kai",
        "name": "Kai",
        "reason": "plate_missing",
    }
    if first is not None:
        entry["first_episode_ordinal"] = first
    api.spine_doc["cast_pictures_owed"] = [entry]


def test_draw_props_sends_objects_only_and_the_price_it_showed(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())

    mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    [body] = api.posted(ENROL)
    assert body is not None and body["objects_only"] is True


def test_a_portrait_owed_for_a_later_episode_does_not_block_draw_props(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    _owes_portrait(api, first=3)
    mp.run_draw_props(desk, out=io.StringIO())

    mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    [body] = api.posted(ENROL)
    assert body is not None and body["objects_only"] is True


@pytest.mark.parametrize("first", [1, None], ids=["this_episode", "no_field"])
def test_a_portrait_owed_for_this_episode_or_unlabelled_still_blocks_draw_props(
    desk: Path, api: FakeApi, first: int | None
) -> None:
    _owed_story(api)
    _owes_portrait(api, first=first)
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(CommandStopped, match="also owes 1 cast picture"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert api.posted(ENROL) == []


@pytest.mark.parametrize(
    "refusal",
    [
        ApiRefused(
            "HTTP 422 POST enrol: extra_forbidden",
            status=422,
            body={
                "detail": [
                    {
                        "type": "extra_forbidden",
                        "loc": ["body", "objects_only"],
                        "msg": "Extra inputs are not permitted",
                    }
                ]
            },
        ),
        ApiRefused(
            "HTTP 422 POST enrol: validation_error",
            status=422,
            body={
                "error": {
                    "code": "validation_error",
                    "message": "invalid request",
                    "details": [
                        {
                            "type": "extra_forbidden",
                            "loc": ["body", "objects_only"],
                            "msg": "Extra inputs are not permitted",
                        }
                    ],
                }
            },
        ),
    ],
    ids=["fastapi_detail", "coded"],
)
def test_an_older_server_stops_draw_props_and_never_retries_without_the_flag(
    desk: Path, api: FakeApi, refusal: ApiRefused
) -> None:
    _owed_story(api)
    api.routes[("POST", ENROL)] = refusal
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(
        CommandStopped, match="doesn't support drawing objects alone yet"
    ):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    bodies = api.posted(ENROL)
    assert len(bodies) == 1
    assert bodies[0] is not None and bodies[0]["objects_only"] is True
    production = load_production(desk)
    assert "draw-props-batch" not in production.pending
    assert not any(unit.startswith("props-owed-") for unit in production.pending)


def test_an_idempotency_conflict_keeps_the_key_in_doubt(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    api.routes[("POST", ENROL)] = api_refused(409, "idempotency_conflict", ENROL)
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(CommandStopped, match="with a different request"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert UNIT in load_production(desk).pending


def test_the_servers_own_objects_only_validation_is_not_read_as_an_older_server(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    api.routes[("POST", ENROL)] = ApiRefused(
        "HTTP 422 POST enrol: validation_error",
        status=422,
        body={
            "error": {
                "code": "validation_error",
                "message": "objects_only requires a whole-cast cast_only run",
            }
        },
    )
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(CommandStopped, match="The server refused the picture job") as e:
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert "doesn't support" not in str(e.value)


def _save_pending_key_from_older_kit(desk: Path) -> str:
    state = load_production(desk)
    state.pending[UNIT] = {
        "key": f"{state.idempotency_prefix}-{UNIT}-a1",
        "job_id": None,
    }
    save_production(desk, state)
    return str(state.pending[UNIT]["key"])


def test_a_conflict_on_a_resend_from_before_the_upgrade_drops_the_key(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())
    _save_pending_key_from_older_kit(desk)
    api.routes[("POST", ENROL)] = api_refused(409, "idempotency_conflict", ENROL)

    with pytest.raises(CommandStopped, match="before draw-props drew objects only"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    production = load_production(desk)
    assert UNIT not in production.pending
    assert production.attempts[UNIT] == 1


@pytest.mark.parametrize(
    "code", ["no_object_pictures_owed", "cast_enrolment_in_progress"]
)
def test_a_mapped_code_on_a_resend_drops_the_key(
    desk: Path, api: FakeApi, code: str
) -> None:
    _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())
    _save_pending_key_from_older_kit(desk)
    api.routes[("POST", ENROL)] = api_refused(
        409 if code == "cast_enrolment_in_progress" else 422, code, ENROL
    )

    with pytest.raises(CommandStopped):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert UNIT not in load_production(desk).pending


def test_an_older_server_on_a_resend_keeps_the_key_in_doubt(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())
    key = _save_pending_key_from_older_kit(desk)
    api.routes[("POST", ENROL)] = ApiRefused(
        "HTTP 422",
        status=422,
        body={
            "detail": [
                {
                    "type": "extra_forbidden",
                    "loc": ["body", "objects_only"],
                    "msg": "Extra inputs are not permitted",
                }
            ]
        },
    )

    with pytest.raises(CommandStopped, match="doesn't support drawing objects alone"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert load_production(desk).pending[UNIT]["key"] == key


@pytest.mark.parametrize(
    ("status", "code", "words"),
    [
        (422, "no_object_pictures_owed", "no object pictures are owed any more"),
        (
            422,
            "objects_only_needs_a_drawn_character",
            "Draw the cast first",
        ),
        (422, "object_pictures_uncompiled", "has not prepared this story's object"),
        (409, "cast_enrolment_in_progress", "Another picture job is already running"),
        (409, "idempotency_conflict", "with a different request"),
    ],
)
def test_each_objects_only_refusal_code_is_said_in_plain_words(
    desk: Path, api: FakeApi, status: int, code: str, words: str
) -> None:
    _owed_story(api)
    api.routes[("POST", ENROL)] = api_refused(status, code, ENROL)
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(CommandStopped, match=words) as stopped:
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert "HTTP" not in str(stopped.value)


UNIT = f"props-owed-{owed_digest([pid for pid, _ in OWED])}"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (409, "pitch_not_approved"),
        (402, "insufficient_credits"),
        (403, "operator_only"),
        (422, "validation_error"),
    ],
)
def test_a_refused_picture_job_drops_the_yes_and_needs_a_fresh_price(
    desk: Path, api: FakeApi, status: int, code: str
) -> None:
    _owed_story(api)
    draw = api.routes[("POST", ENROL)]
    api.routes[("POST", ENROL)] = api_refused(status, code, ENROL)
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(
        CommandStopped,
        match=rf"^The server refused the picture job: HTTP {status} .*{code}: the server's own words\. "
        r"Nothing was sent; run the command again for a fresh price\.$",
    ):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    production = load_production(desk)
    assert "draw-props-batch" not in production.pending
    assert UNIT not in production.pending
    assert UNIT not in production.drawing_estimates
    assert production.attempts[UNIT] == 1
    with pytest.raises(CommandStopped, match="no price was shown"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert len(api.posted(ENROL)) == 1, "the old yes never sends again"
    api.routes[("POST", ENROL)] = draw
    mp.run_draw_props(desk, out=io.StringIO())
    mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    prefix = load_production(desk).idempotency_prefix
    assert _enrol_keys(api) == [f"{prefix}-{UNIT}-a1", f"{prefix}-{UNIT}-a2"]


@pytest.mark.parametrize(
    "lost",
    [
        httpx.ConnectError("connection refused"),
        httpx.ReadTimeout("timed out"),
        api_refused(500, "internal_error", ENROL),
        api_refused(403, None, ENROL),
    ],
    ids=["connect", "timeout", "5xx", "no_drama_code"],
)
def test_a_send_with_no_clear_refusal_keeps_the_yes_and_resumes_under_the_same_key(
    desk: Path, api: FakeApi, lost: BaseException
) -> None:
    count = _owed_story(api)
    draw = api.routes[("POST", ENROL)]

    def lost_once(m: str, p: str, body: dict[str, Any] | None) -> dict[str, Any]:
        api.routes[("POST", ENROL)] = draw
        raise lost

    api.routes[("POST", ENROL)] = lost_once
    mp.run_draw_props(desk, out=io.StringIO())
    with pytest.raises(type(lost)):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert UNIT in load_production(desk).pending
    out = io.StringIO()

    mp.run_draw_props(desk, out=out)

    assert "no second charge" in out.getvalue()
    prefix = load_production(desk).idempotency_prefix
    assert _enrol_keys(api) == [f"{prefix}-{UNIT}-a1"] * 2, "resent under the same key"
    assert count["enrol"] == 1, "one job admitted in all"
    assert len(load_series(desk).spend_log) == 2


def test_a_refused_resend_after_a_lost_answer_keeps_the_key_and_sends_nothing_more(
    desk: Path, api: FakeApi
) -> None:
    count = _owed_story(api)
    draw = api.routes[("POST", ENROL)]

    def lost(*_a: Any) -> dict[str, Any]:
        raise httpx.ReadTimeout("timed out")

    api.routes[("POST", ENROL)] = lost
    mp.run_draw_props(desk, out=io.StringIO())
    with pytest.raises(httpx.ReadTimeout):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    api.routes[("POST", ENROL)] = api_refused(409, "pitch_not_approved", ENROL)

    with pytest.raises(
        CommandStopped,
        match=r"^The server refused a resend, but the first send may have started a job; "
        r"nothing more was sent \(send key \S+-%s-a1\)\. "
        r"Give engineering that send key so they can check whether a picture job started "
        r"under it, and run again only once they say it did not\.$" % UNIT,
    ):
        mp.run_draw_props(desk, out=io.StringIO())

    production = load_production(desk)
    assert "draw-props-batch" in production.pending
    assert production.pending[UNIT]["key"].endswith(f"-{UNIT}-a1")
    assert UNIT not in production.attempts, "no new key"
    api.routes[("POST", ENROL)] = draw
    mp.run_draw_props(desk, out=io.StringIO())
    prefix = load_production(desk).idempotency_prefix
    assert _enrol_keys(api) == [f"{prefix}-{UNIT}-a1"] * 3
    assert count["enrol"] == 1


def test_a_send_refused_because_the_story_changed_asks_a_fresh_price(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    api.routes[("POST", ENROL)] = api_refused(
        409, "plan_media_spine_version_stale", ENROL
    )
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(StoryChanged):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    production = load_production(desk)
    assert "draw-props-batch" not in production.pending
    assert UNIT not in production.pending
    assert production.attempts[UNIT] == 1
    with pytest.raises(CommandStopped, match="no price was shown"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert len(api.posted(ENROL)) == 1


@pytest.mark.parametrize(
    ("status", "body", "counted"),
    [
        (409, {"error": {"code": "pitch_not_approved"}}, True),
        (409, {"code": "pitch_not_approved"}, True),
        (403, "<html>403 Forbidden</html>", False),
        (403, {"error": {"code": 7}}, False),
        (409, {"error": {"code": "idempotency_conflict"}}, False),
        (500, {"error": {"code": "internal_error"}}, False),
    ],
)
def test_only_a_coded_4xx_counts_as_a_send_that_started_nothing(
    status: int, body: Any, counted: bool
) -> None:
    refused = ApiRefused("refused", status=status, body=body)

    assert episode_commands.started_nothing(refused) is counted


def test_a_server_count_the_story_does_not_match_refuses_the_yes(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    api.routes[("GET", MISSING)]["pictures_owed"] = 3
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(
        CommandStopped,
        match=r"server counts 3 object picture\(s\) owed, but the story as read shows 2",
    ):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert api.posted(ENROL) == []


def _suggest(api: FakeApi, *pids: str, proposed: bool = True) -> None:
    for card in api.spine_doc["props"]:
        if card["prop_id"] in pids:
            card["proposed"] = proposed


@pytest.mark.parametrize("confirm", [False, True])
def test_waiting_suggestions_stop_draw_props_plainly_before_any_price_or_send(
    desk: Path, api: FakeApi, confirm: bool
) -> None:
    _owed_story(api)
    api.routes[("GET", MISSING)]["pictures_owed"] = 3
    _suggest(api, OWED[1][0])
    out = io.StringIO()

    with pytest.raises(
        CommandStopped,
        match=r"1 suggested object\(s\) are waiting: Ring\. The picture job would draw them too, "
        r"so keep each with `keep-prop` or remove it with `remove-prop` first, then run draw-props again",
    ):
        mp.run_draw_props(desk, confirm_spend=confirm, out=out)

    assert "costs about" not in out.getvalue()
    assert api.posted(ENROL) == []
    assert load_production(desk).drawing_estimates == {}
    assert load_series(desk).spend_log == []


def test_waiting_suggestions_stop_a_current_server_count_too(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    _suggest(api, *(pid for pid, _ in OWED))

    with pytest.raises(
        CommandStopped, match=r"2 suggested object\(s\) are waiting: Umbrella, Ring"
    ):
        mp.run_draw_props(desk, out=io.StringIO())

    assert api.posted(ENROL) == []


def test_a_kept_suggestion_is_counted_like_any_owed_object(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    _suggest(api, *(pid for pid, _ in OWED), proposed=False)
    out = io.StringIO()

    assert mp.run_draw_props(desk, out=out) == []

    assert "2 object picture(s) owed; drawing them costs about $0.30" in out.getvalue()


@pytest.mark.parametrize("cap", [float("nan"), float("inf"), -1.0])
def test_a_bad_cap_is_refused_before_anything_is_sent(
    desk: Path, api: FakeApi, cap: float
) -> None:
    _owed_story(api)

    with pytest.raises(CommandStopped, match="--max-usd must be"):
        mp.run_draw_props(desk, confirm_spend=True, max_usd=cap, out=io.StringIO())

    assert api.calls == []


def test_a_run_cut_off_after_the_job_finished_is_picked_up_with_nothing_owed(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())
    finish = mp._finish_batch

    def cut_off(*_a: Any, **_kw: Any) -> list[Path]:
        raise KeyboardInterrupt

    monkeypatch.setattr(mp, "_finish_batch", cut_off)
    with pytest.raises(KeyboardInterrupt):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert load_series(desk).spend_log == []
    monkeypatch.setattr(mp, "_finish_batch", finish)
    api.routes[("GET", MISSING)] = {
        **_missing(),
        "pictures_owed": 0,
        "draw_cost_usd": 0.0,
    }
    out = io.StringIO()

    paths = mp.run_draw_props(desk, out=out)

    assert "no second charge" in out.getvalue()
    assert len(api.posted(ENROL)) == 1
    assert sorted(p.name for p in paths) == [
        "object-ring-ep01-v1.png",
        "object-umbrella-ep01-v1.png",
    ]
    assert [(e.unit, round(e.usd, 2)) for e in load_series(desk).spend_log] == [
        ("object-picture:prop_umbrella", 0.15),
        ("object-picture:prop_ring", 0.15),
    ]
    assert mp.run_draw_props(desk, out=io.StringIO()) == [], "the batch is cleared"


def test_a_run_cut_off_mid_job_picks_up_the_same_job_after_the_owed_set_shrank(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owed_story(api)

    def enrol_umbrella_only(
        _m: str, _p: str, _body: dict[str, Any] | None
    ) -> dict[str, Any]:
        api.jobs["job_props_1"] = {"job_id": "job_props_1", "status": "completed"}
        api.spine_doc["media_assets"].append(
            {
                "relation_type": "prop",
                "relation_id": "prop_umbrella",
                "kind": "still",
                "url": "https://r2.example/prop_umbrella.png",
                "source_job_id": "job_prop_umbrella_1",
                "stale": False,
                "review_state": "pending",
            }
        )
        return {"job_id": "job_props_1"}

    api.routes[("POST", ENROL)] = enrol_umbrella_only
    poll = api.poll_job

    def watch_cut_off(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise KeyboardInterrupt

    mp.run_draw_props(desk, out=io.StringIO())
    monkeypatch.setattr(api, "poll_job", watch_cut_off)
    with pytest.raises(KeyboardInterrupt):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    monkeypatch.setattr(api, "poll_job", poll)
    api.routes[("GET", MISSING)] = {
        **_missing(),
        "pictures_owed": 1,
        "draw_cost_usd": 0.15,
    }
    out = io.StringIO()

    paths = mp.run_draw_props(desk, confirm_spend=True, out=out)

    said = out.getvalue()
    assert len(api.posted(ENROL)) == 1, "the same job is picked up, never sent again"
    assert [p.name for p in paths] == ["object-umbrella-ep01-v1.png"]
    assert [(e.unit, round(e.usd, 2)) for e in load_series(desk).spend_log] == [
        ("object-picture:prop_umbrella", 0.15)
    ]
    assert "1 object picture(s) are still owed (Ring)" in said


def _cut_off_while_watching(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ask, then say yes and lose the kit while it watches the job (the job stays pending)."""

    mp.run_draw_props(desk, out=io.StringIO())
    poll = api.poll_job

    def watch_cut_off(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise KeyboardInterrupt

    monkeypatch.setattr(api, "poll_job", watch_cut_off)
    with pytest.raises(KeyboardInterrupt):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    monkeypatch.setattr(api, "poll_job", poll)


def test_a_batch_for_another_story_is_dropped_and_nothing_is_booked(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owed_story(api)
    _cut_off_while_watching(desk, api, monkeypatch)
    production = load_production(desk)
    production.pending["draw-props-batch"]["spine_id"] = "sp_old"
    save_production(desk, production)
    out = io.StringIO()

    assert mp.run_draw_props(desk, out=out) == []

    said = out.getvalue()
    assert "was for another story (sp_old)" in said
    assert "drawing them costs about $0.30 in all" in said, "priced afresh"
    assert "draw-props-batch" not in load_production(desk).pending
    assert load_series(desk).spend_log == []


def test_pictures_another_run_drew_meanwhile_are_not_booked(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owed_story(api)

    def enrol_draws_nothing(*_a: Any) -> dict[str, Any]:
        api.jobs["job_props_1"] = {"job_id": "job_props_1", "status": "completed"}
        return {"job_id": "job_props_1"}

    api.routes[("POST", ENROL)] = enrol_draws_nothing
    _cut_off_while_watching(desk, api, monkeypatch)
    for pid, _ in OWED:
        api.spine_doc["media_assets"].append(
            {
                "relation_type": "prop",
                "relation_id": pid,
                "kind": "still",
                "url": f"https://r2.example/{pid}-plates.png",
                "source_job_id": f"job_prop_{pid}_plates",
                "stale": False,
            }
        )
    production = load_production(desk)
    production.attempts["plates-ep01"] = 1
    save_production(desk, production)
    out = io.StringIO()

    with pytest.raises(
        CommandStopped, match="no object has a new picture from this job"
    ):
        mp.run_draw_props(desk, out=out)

    assert "Umbrella, Ring: drawn, but not provably by this job" in out.getvalue()
    assert load_series(desk).spend_log == []
    assert "draw-props-batch" not in load_production(desk).pending


def test_a_failed_job_clears_the_batch_and_the_next_run_prices_afresh(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)

    def failed(*_a: Any) -> dict[str, Any]:
        api.jobs["job_props_1"] = {
            "job_id": "job_props_1",
            "status": "failed",
            "error": {
                "code": "provider_failed",
                "message": "the picture service failed",
            },
        }
        return {"job_id": "job_props_1"}

    api.routes[("POST", ENROL)] = failed
    mp.run_draw_props(desk, out=io.StringIO())
    out = io.StringIO()

    with pytest.raises(CommandStopped):
        mp.run_draw_props(desk, confirm_spend=True, out=out)

    assert "draw-props booked nothing from it" in out.getvalue()
    assert "draw-props-batch" not in load_production(desk).pending
    again = io.StringIO()
    mp.run_draw_props(desk, out=again)
    assert "Picking up" not in again.getvalue()
    assert "drawing them costs about $0.30 in all" in again.getvalue()
    assert load_series(desk).spend_log == []


def test_a_crash_mid_booking_books_each_picture_once(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owed_story(api)
    mp.run_draw_props(desk, out=io.StringIO())
    book = mp.record_spend
    calls = {"n": 0}

    def crash_after_one(*a: Any, **kw: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return book(*a, **kw)

    monkeypatch.setattr(mp, "record_spend", crash_after_one)
    with pytest.raises(KeyboardInterrupt):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    monkeypatch.setattr(mp, "record_spend", book)

    mp.run_draw_props(desk, out=io.StringIO())

    assert [(e.unit, round(e.usd, 2)) for e in load_series(desk).spend_log] == [
        ("object-picture:prop_umbrella", 0.15),
        ("object-picture:prop_ring", 0.15),
    ]
    assert len(api.posted(ENROL)) == 1


def test_an_unreadable_batch_is_dropped_with_a_plain_message(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)
    production = load_production(desk)
    production.pending["draw-props-batch"] = {"unit": 3}
    save_production(desk, production)
    out = io.StringIO()

    assert mp.run_draw_props(desk, out=out) == []

    assert "could not be read, so it was dropped" in out.getvalue()
    assert "draw-props-batch" not in load_production(desk).pending


STALE_JOB = {
    "job_id": "job_stale",
    "status": "failed",
    "error": {"code": "plan_media_spine_version_stale", "message": "the spine changed"},
}


def test_a_story_changed_mid_draw_sends_nothing_more_and_asks_a_fresh_price(
    desk: Path, api: FakeApi
) -> None:
    _owed_story(api)

    def stale(*_a: Any) -> dict[str, Any]:
        api.jobs["job_stale"] = STALE_JOB
        return {"job_id": "job_stale"}

    api.routes[("POST", ENROL)] = stale
    mp.run_draw_props(desk, out=io.StringIO())

    with pytest.raises(
        CommandStopped, match="The story changed after the price was shown"
    ):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert len(api.posted(ENROL)) == 1, "no second send under the old price"
    assert "draw-props-batch" not in load_production(desk).pending
    with pytest.raises(CommandStopped, match="no price was shown"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert len(api.posted(ENROL)) == 1
    assert load_series(desk).spend_log == []


@pytest.mark.parametrize("ended", ["failed", "cancelled"])
def test_a_saved_job_that_ended_is_never_sent_again_under_the_old_yes(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    _owed_story(api)
    _cut_off_while_watching(desk, api, monkeypatch)
    api.routes[("GET", "/v1/video-generations/job_props_1")] = {
        "job_id": "job_props_1",
        "status": ended,
    }

    with pytest.raises(CommandStopped, match=f"ended {ended}; nothing more was sent"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert len(api.posted(ENROL)) == 1
    production = load_production(desk)
    assert "draw-props-batch" not in production.pending
    assert not any(unit.startswith("props-owed-") for unit in production.pending)
    assert load_series(desk).spend_log == []


def test_a_saved_job_running_at_the_first_look_that_then_fails_is_not_sent_again(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _owed_story(api)
    _cut_off_while_watching(desk, api, monkeypatch)
    api.routes[("GET", "/v1/video-generations/job_props_1")] = {
        "job_id": "job_props_1",
        "status": "running",
    }
    api.jobs["job_props_1"] = {
        "job_id": "job_props_1",
        "status": "failed",
        "error": {"code": "provider_failed", "message": "the picture service failed"},
    }

    with pytest.raises(CommandStopped):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())

    assert len(api.posted(ENROL)) == 1, "picked up, never sent again"
    assert "draw-props-batch" not in load_production(desk).pending
    with pytest.raises(CommandStopped, match="did NOT draw"):
        mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert len(api.posted(ENROL)) == 1, "the old yes never sends again"
    assert load_series(desk).spend_log == []
