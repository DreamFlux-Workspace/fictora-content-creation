"""The plates price counts the objects the server's picture job draws, suggestions included.

``cast/enrol`` draws a suggested object (``proposed: true``) with the cast, but the kit's own
object list leaves suggestions out, so the shown price could be lower than the spend. The object
part now comes from the server's ``story-objects/missing`` answer (``draw_cost_usd``), never
below the kit's own count.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from conftest import set_phase
from creation import orchestrate
from creation.ops.floor import record_spend, take_job_booked
from creation.ops.state import load_series
from creation.production_state import load_production
from fake_api import FakeApi

MISSING = "/v1/spines/sp1/story-objects/missing"
SUGGESTED = {
    "prop_id": "prop_sign",
    "name": "Wooden Sign",
    "object_kind": "sign",
    "scale_clause": "a shop sign",
    "proposed": True,
}
KEPT = {
    "prop_id": "prop_lamp",
    "name": "Brass Lamp",
    "object_kind": "lamp",
    "scale_clause": "a table lamp",
}


def _cast_count(api: FakeApi) -> int:
    from creation.new_cast import drawn_cast_rows

    return len(drawn_cast_rows(api.spine_doc))


def _plates_price(
    desk: Path, api: FakeApi, props: list[dict[str, Any]], missing: Any
) -> tuple[str, float]:
    api.spine_doc["props"] = props
    set_phase(desk, "ready_cast_enrol")
    if missing is not None:
        api.routes[("GET", MISSING)] = missing
    result = orchestrate.run_step(desk)
    shown = load_production(desk).drawing_estimates["plates-ep01"]
    return result.message, shown


def test_the_server_count_with_a_suggestion_sets_the_object_price(
    desk: Path, api: FakeApi
) -> None:
    cast = _cast_count(api)
    message, shown = _plates_price(
        desk,
        api,
        [SUGGESTED],
        {"pictures_owed": 1, "sheets": 1, "draw_cost_usd": 0.30},
    )

    assert shown == pytest.approx(0.30 * cast + 0.30)
    assert f"{cast} character picture(s) + 1 object picture(s)" in message
    assert f"about ${shown:.2f}" in message
    assert "Nothing drawn yet" in message


def test_an_older_server_falls_back_to_the_kits_count_and_says_so(
    desk: Path, api: FakeApi
) -> None:
    cast = _cast_count(api)
    message, shown = _plates_price(desk, api, [KEPT], None)

    assert shown == pytest.approx(0.30 * cast + 0.30)
    assert "an older server" in message
    assert "+ 1 object picture(s)" in message


def test_a_field_that_is_not_a_number_is_an_older_server(
    desk: Path, api: FakeApi
) -> None:
    cast = _cast_count(api)
    message, shown = _plates_price(
        desk, api, [KEPT], {"pictures_owed": 1, "draw_cost_usd": "free"}
    )

    assert shown == pytest.approx(0.30 * cast + 0.30)
    assert "an older server" in message


def test_a_lower_server_count_never_lowers_the_price(desk: Path, api: FakeApi) -> None:
    cast = _cast_count(api)
    message, shown = _plates_price(
        desk,
        api,
        [KEPT],
        {"pictures_owed": 0, "sheets": 0, "draw_cost_usd": 0.0},
    )

    assert shown == pytest.approx(0.30 * cast + 0.30)
    assert "the higher price is shown" in message


def test_no_objects_anywhere_keeps_todays_price_line(desk: Path, api: FakeApi) -> None:
    cast = _cast_count(api)
    message, shown = _plates_price(
        desk, api, [], {"pictures_owed": 0, "draw_cost_usd": 0.0}
    )

    assert shown == pytest.approx(0.30 * cast)
    assert f"{cast} character picture(s), about" in message


def test_the_confirm_stops_when_the_server_price_rose_after_it_was_shown(
    desk: Path, api: FakeApi
) -> None:
    _plates_price(desk, api, [SUGGESTED], {"pictures_owed": 1, "draw_cost_usd": 0.30})
    api.routes[("GET", MISSING)] = {"pictures_owed": 2, "draw_cost_usd": 0.60}

    with pytest.raises(RuntimeError, match="now .*not the .* that was shown"):
        orchestrate.run_step(desk, confirm_spend=True)

    assert not api.posted("/v1/spines/sp1/cast/enrol")


def test_the_confirm_draws_at_the_price_that_was_shown(
    desk: Path, api: FakeApi
) -> None:
    _plates_price(desk, api, [SUGGESTED], {"pictures_owed": 1, "draw_cost_usd": 0.30})
    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = {"job_id": "job_cast"}
    api.jobs["job_cast"] = {"status": "completed"}

    orchestrate.run_step(desk, confirm_spend=True)

    assert api.posted("/v1/spines/sp1/cast/enrol")


@pytest.mark.parametrize("status", [500, 503, 403])
def test_an_unreadable_object_price_stops_the_show_and_sends_nothing(
    desk: Path, api: FakeApi, status: int
) -> None:
    api.spine_doc["props"] = [KEPT]
    set_phase(desk, "ready_cast_enrol")
    api.routes[("GET", MISSING)] = (status, {"error": {"code": "x"}})

    with pytest.raises(RuntimeError, match=rf"HTTP {status}\); nothing was sent"):
        orchestrate.run_step(desk)

    assert "plates-ep01" not in load_production(desk).drawing_estimates


@pytest.mark.parametrize("status", [500, 503, 403])
def test_an_unreadable_object_price_stops_the_confirm_and_sends_nothing(
    desk: Path, api: FakeApi, status: int
) -> None:
    _plates_price(desk, api, [SUGGESTED], {"pictures_owed": 1, "draw_cost_usd": 0.30})
    api.routes[("GET", MISSING)] = (status, {"error": {"code": "x"}})

    with pytest.raises(RuntimeError, match=rf"HTTP {status}\); nothing was sent"):
        orchestrate.run_step(desk, confirm_spend=True)

    assert not api.posted("/v1/spines/sp1/cast/enrol")


def _confirm_with_after(desk: Path, api: FakeApi, after: Any) -> dict[str, Any]:
    _plates_price(desk, api, [SUGGESTED], {"pictures_owed": 1, "draw_cost_usd": 0.30})

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        api.routes[("GET", MISSING)] = after
        return {"job_id": "job_cast"}

    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = enrol
    api.jobs["job_cast"] = {"status": "completed"}
    orchestrate.run_step(desk, confirm_spend=True)
    return {e.unit: e for e in load_series(desk).spend_log}


def test_the_ledger_books_the_confirmed_server_object_price_once(
    desk: Path, api: FakeApi
) -> None:
    log = _confirm_with_after(desk, api, {"pictures_owed": 0, "draw_cost_usd": 0.0})

    line = log["object pictures x1 of 1 (server price, pro rata)"]
    assert line.usd == pytest.approx(0.30)
    assert line.job_id == "job_cast"
    assert take_job_booked(desk, "job_cast")


def test_no_object_line_is_booked_when_the_owed_count_did_not_drop(
    desk: Path, api: FakeApi
) -> None:
    log = _confirm_with_after(desk, api, {"pictures_owed": 1, "draw_cost_usd": 0.30})

    assert not [unit for unit in log if unit.startswith("object pictures")]
    notes = "\n".join(p.read_text() for p in desk.glob("ep01/run-notes.md"))
    assert "no object line was booked" in notes


def test_an_unreadable_recount_books_the_confirmed_price_as_unverified(
    desk: Path, api: FakeApi
) -> None:
    log = _confirm_with_after(desk, api, (503, {"error": {"code": "busy"}}))

    assert log["object pictures (server price)"].usd == pytest.approx(0.30)
    notes = "\n".join(p.read_text() for p in desk.glob("ep01/run-notes.md"))
    assert "unverified" in notes


def test_a_partial_draw_books_the_drawn_share_of_the_price(
    desk: Path, api: FakeApi
) -> None:
    _plates_price(desk, api, [KEPT], {"pictures_owed": 3, "draw_cost_usd": 0.90})

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        api.routes[("GET", MISSING)] = {"pictures_owed": 1, "draw_cost_usd": 0.30}
        return {"job_id": "job_cast"}

    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = enrol
    api.jobs["job_cast"] = {"status": "completed"}
    orchestrate.run_step(desk, confirm_spend=True)
    log = {e.unit: e for e in load_series(desk).spend_log}

    line = log["object pictures x2 of 3 (server price, pro rata)"]
    assert line.usd == pytest.approx(0.60)
    assert line.job_id == "job_cast"


def _count_price_reads(api: FakeApi) -> list[str]:
    reads: list[str] = []
    inner = api.get_optional

    def counting(path: str) -> tuple[int, Any]:
        if path == MISSING:
            reads.append(path)
        return inner(path)

    api.get_optional = counting  # type: ignore[method-assign]
    return reads


def test_a_legacy_desk_never_reads_the_object_price(desk: Path, api: FakeApi) -> None:
    from creation.rules_epoch import run_rules_epoch

    run_rules_epoch(desk, set_to="legacy", out=io.StringIO())
    api.spine_doc["props"] = [KEPT]
    set_phase(desk, "ready_cast_enrol")
    api.routes[("GET", MISSING)] = (500, {"error": {"code": "x"}})
    reads = _count_price_reads(api)
    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = {"job_id": "job_cast"}
    api.jobs["job_cast"] = {"status": "completed"}

    orchestrate.run_step(desk)

    assert reads == []
    assert api.posted("/v1/spines/sp1/cast/enrol")


def test_one_500_then_a_200_is_priced(desk: Path, api: FakeApi) -> None:
    api.spine_doc["props"] = [KEPT]
    set_phase(desk, "ready_cast_enrol")
    answers = iter([(500, {"error": {"code": "x"}})])

    def route(_m: str, _p: str, _b: dict[str, Any] | None) -> Any:
        return next(answers, (200, {"pictures_owed": 1, "draw_cost_usd": 0.30}))

    api.routes[("GET", MISSING)] = route
    inner = api.get_optional
    api.get_optional = lambda path: (  # type: ignore[method-assign]
        (lambda r: r if isinstance(r, tuple) else (200, r))(inner(path))
    )

    result = orchestrate.run_step(desk)

    assert "1 object picture(s)" in result.message


def test_two_500s_stop_the_show(desk: Path, api: FakeApi) -> None:
    api.spine_doc["props"] = [KEPT]
    set_phase(desk, "ready_cast_enrol")
    api.routes[("GET", MISSING)] = (500, {"error": {"code": "x"}})
    reads = _count_price_reads(api)

    with pytest.raises(RuntimeError, match=r"HTTP 500\); nothing was sent"):
        orchestrate.run_step(desk)

    assert len(reads) == 2


def test_a_server_count_that_rose_falls_back_to_the_kits_own_drop(
    desk: Path, api: FakeApi
) -> None:
    _plates_price(desk, api, [KEPT], {"pictures_owed": 1, "draw_cost_usd": 0.30})

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        api.spine_doc["media_assets"] = [
            {
                "relation_type": "prop",
                "relation_id": "prop_lamp",
                "kind": "still",
                "url": "https://example.invalid/lamp.png",
            }
        ]
        api.routes[("GET", MISSING)] = {"pictures_owed": 2, "draw_cost_usd": 0.60}
        return {"job_id": "job_cast"}

    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = enrol
    api.jobs["job_cast"] = {"status": "completed"}
    orchestrate.run_step(desk, confirm_spend=True)
    log = {e.unit: e for e in load_series(desk).spend_log}

    line = log["object pictures x1 of 1 (server price, pro rata)"]
    assert line.usd == pytest.approx(0.30)


def test_a_rising_count_with_no_kit_drop_books_nothing_and_says_so(
    desk: Path, api: FakeApi
) -> None:
    log = _confirm_with_after(desk, api, {"pictures_owed": 2, "draw_cost_usd": 0.60})

    assert not [unit for unit in log if unit.startswith("object pictures")]
    notes = "\n".join(p.read_text() for p in desk.glob("ep01/run-notes.md"))
    assert "may have risen during the job" in notes


def test_a_legacy_desk_books_the_flat_plates_line(desk: Path, api: FakeApi) -> None:
    from creation.rules_epoch import run_rules_epoch

    run_rules_epoch(desk, set_to="legacy", out=io.StringIO())
    set_phase(desk, "ready_cast_enrol")
    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = {"job_id": "job_cast"}
    api.jobs["job_cast"] = {"status": "completed"}
    orchestrate.run_step(desk)

    units = [e.unit for e in load_series(desk).spend_log]
    assert units
    assert all(u.startswith("plates x") for u in units)


def test_a_plates_job_collected_again_is_not_booked_again(
    desk: Path, api: FakeApi
) -> None:
    record_spend(desk, episode=1, usd=0.30, unit="plates x1", job_id="job_cast")

    _confirm_with_after(desk, api, {"pictures_owed": 0, "draw_cost_usd": 0.0})

    assert [e.unit for e in load_series(desk).spend_log] == ["plates x1"]
