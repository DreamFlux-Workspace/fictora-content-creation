"""`step` on a desk whose boards the server already drew picks them up: no price, no draw, nothing booked.

Low Tide ep 2 (16 Oct 2026): the server held both takes' boards from an earlier run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import SHOWN_PRICES, set_phase
from creation import orchestrate
from creation.ops.floor import load_series
from creation.production_state import load_production
from fake_api import FakeApi

ENROL = "/v1/spines/sp1/boards/enrol"
EXPOSURE = "/v1/spines/sp1/episodes/1/boards/exposure"


def _board_spend(desk: Path) -> list[float]:
    return [entry.usd for entry in load_series(desk).spend_log if entry.unit == "board"]


def test_boards_the_server_already_drew_are_picked_up_with_no_price_and_no_spend(
    desk: Path, api: FakeApi
) -> None:
    api.spine_doc["media_assets"][0]["source_job_id"] = "job_board_ep01_set01"
    api.routes[("GET", EXPOSURE)] = {"boards": []}
    set_phase(desk, "ready_boards_enrol")

    result = orchestrate.run_step(desk)

    assert result.phase == "wait_board" and load_production(desk).phase == "wait_board"
    assert api.posted(ENROL) == []
    assert _board_spend(desk) == []
    assert (
        "Picked up 1 board(s): $0.00 booked (already drawn on the server; nothing new drawn)."
        in result.message
    )


def test_a_board_the_server_did_not_draw_is_still_priced_first(
    desk: Path, api: FakeApi
) -> None:
    # No drawing job on the board (or a stale one): the step prices the draw and sends nothing.
    set_phase(desk, "ready_boards_enrol")

    result = orchestrate.run_step(desk)

    assert (
        result.phase == "ready_boards_enrol" and "Nothing drawn yet" in result.message
    )
    stale = api.spine_doc["media_assets"][0]
    stale.update(source_job_id="job_old", stale=True)
    assert orchestrate.run_step(desk).phase == "ready_boards_enrol"
    assert api.posted(ENROL) == []


def test_an_enrol_the_server_answers_already_drawn_books_nothing(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("POST", ENROL)] = SystemExit("HTTP 409 boards_already_generated")
    api.routes[("GET", EXPOSURE)] = {"boards": []}
    set_phase(desk, "ready_boards_enrol", drawing_estimates=SHOWN_PRICES)

    result = orchestrate.run_step(desk, confirm_spend=True)

    assert result.phase == "wait_board"
    assert _board_spend(desk) == []
    assert "$0.00 booked (already drawn on the server" in result.message


def _enrol_answers(desk: Path, api: FakeApi, job: dict[str, object]) -> None:
    api.routes[("POST", ENROL)] = job
    api.jobs[str(job["job_id"])] = {"status": "completed"}
    api.routes[("GET", EXPOSURE)] = {"boards": []}
    set_phase(desk, "ready_boards_enrol", drawing_estimates=SHOWN_PRICES)


def test_a_film_handed_back_for_the_boards_stops_with_no_poll_and_nothing_booked(
    desk: Path, api: FakeApi
) -> None:
    _enrol_answers(desk, api, {"job_id": "job_video_9", "episode_count": 3})

    with pytest.raises(SystemExit) as stopped:
        orchestrate.run_step(desk, confirm_spend=True)

    assert str(stopped.value) == (
        "Another run is open on this story (job job_video_9), not episode 1's boards; "
        "draw episode 1's boards after it finishes."
    )
    assert api.polled == [] and _board_spend(desk) == []
    assert len(api.posted(ENROL)) == 1


def test_a_boards_run_covering_the_episode_is_polled(desk: Path, api: FakeApi) -> None:
    _enrol_answers(desk, api, {"job_id": "job_boards_7", "episode_count": 3})

    result = orchestrate.run_step(desk, confirm_spend=True)

    assert api.polled == [("job_boards_7", True)] and result.phase == "wait_board"


def test_a_boards_run_with_too_few_episodes_stops(desk: Path, api: FakeApi) -> None:
    _enrol_answers(desk, api, {"job_id": "job_boards_7", "episode_count": 0})

    with pytest.raises(SystemExit, match="draw episode 1's boards after it finishes"):
        orchestrate.run_step(desk, confirm_spend=True)

    assert api.polled == [] and _board_spend(desk) == []


def test_a_single_board_redraw_handed_back_stops(desk: Path, api: FakeApi) -> None:
    _enrol_answers(desk, api, {"job_id": "job_board_regen_4", "episode_count": 1})

    with pytest.raises(SystemExit, match="job job_board_regen_4"):
        orchestrate.run_step(desk, confirm_spend=True)

    assert api.polled == [] and _board_spend(desk) == []


def test_a_boards_run_without_an_episode_count_is_polled(
    desk: Path, api: FakeApi
) -> None:
    _enrol_answers(desk, api, {"job_id": "job_boards_7"})

    result = orchestrate.run_step(desk, confirm_spend=True)

    assert api.polled == [("job_boards_7", True)] and result.phase == "wait_board"
