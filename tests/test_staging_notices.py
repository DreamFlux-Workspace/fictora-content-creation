"""The server's staging notices are printed after a boards run and a one-board redraw, word for word."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from conftest import SHOWN_PRICES, set_phase
from creation import episode_commands as ec
from creation import orchestrate
from creation.staging_notices import HEADER, staging_notice_lines
from fake_api import FakeApi
from test_redraw_board_note import _record_digest, _regen_routes

ENROL = "/v1/spines/sp1/boards/enrol"
EXPOSURE = "/v1/spines/sp1/episodes/1/boards/exposure"
JAPANESE = "2番目のショットにミオはもういません。"
NOTICES = [
    {
        "code": "person_left_shot",
        "message": "Mio is no longer in shot 2.",
        "take": 2,
        "values": {"people": ["Mio"], "shots": ["2"]},
    },
    {"code": "a_code_the_kit_never_heard_of", "message": JAPANESE},
]


def _boards_run(desk: Path, api: FakeApi, terminal: dict[str, Any]) -> str:
    api.routes[("POST", ENROL)] = {"job_id": "job_boards_7", "episode_count": 1}
    api.jobs["job_boards_7"] = terminal
    api.routes[("GET", EXPOSURE)] = {"boards": []}
    set_phase(desk, "ready_boards_enrol", drawing_estimates=SHOWN_PRICES)
    return orchestrate.run_step(desk, confirm_spend=True).message


def _redraw(desk: Path, api: FakeApi, terminal: dict[str, Any]) -> str:
    _record_digest(desk, api)
    _regen_routes(api)
    api.jobs["job_redraw"] = terminal
    out = io.StringIO()
    ec.run_redraw_board(
        desk, episode=1, take_id="t1", cause="again", reroll=True, out=out
    )
    return out.getvalue()


def test_a_boards_run_prints_each_notice_unchanged(desk: Path, api: FakeApi) -> None:
    said = _boards_run(
        desk,
        api,
        {"status": "completed", "output": {"staging_notices": NOTICES}},
    )

    assert f"{HEADER}\n  Mio is no longer in shot 2.\n  {JAPANESE}" in said


def test_a_redraw_prints_each_notice_unchanged(desk: Path, api: FakeApi) -> None:
    said = _redraw(
        desk,
        api,
        {"status": "completed", "output": {"staging_notices": NOTICES}},
    )

    assert f"{HEADER}\n  Mio is no longer in shot 2.\n  {JAPANESE}" in said


def test_nothing_is_printed_when_there_are_no_notices(desk: Path, api: FakeApi) -> None:
    assert HEADER not in _boards_run(desk, api, {"status": "completed"})


def test_a_redraw_without_notices_prints_no_header(desk: Path, api: FakeApi) -> None:
    said = _redraw(
        desk, api, {"status": "completed", "output": {"staging_notices": []}}
    )

    assert HEADER not in said


@pytest.mark.parametrize(
    "terminal",
    [
        None,
        "done",
        {"output": "x"},
        {"output": {"staging_notices": "Mio left"}},
        {"output": {"staging_notices": [None, 3, "text", {}, {"message": 7}]}},
        {"output": {"staging_notices": [{"message": "   "}]}},
    ],
)
def test_malformed_notices_print_nothing_and_never_raise(terminal: Any) -> None:
    assert staging_notice_lines(terminal) == []


def test_a_malformed_entry_does_not_hide_the_good_ones() -> None:
    lines = staging_notice_lines(
        {"result": {"staging_notices": [None, {"message": "Mio is in shot 3."}]}}
    )

    assert lines == [HEADER, "  Mio is in shot 3."]
