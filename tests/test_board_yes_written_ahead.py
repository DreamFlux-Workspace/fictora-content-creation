"""A desk written ahead approves an earlier episode's redrawn boards (Okihai, 14 Dec 2026).

`approve --gate board` only reached the desk's current episode, so an earlier episode's redrawn
boards could not get their yes; `--episode N` sends it for that episode.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import set_phase

from creation.cli_produce import main as produce_main
from creation.ops.state import episode_by_ordinal, load_series
from creation.production_state import load_production
from fake_api import FakeApi, png_bytes

EPISODE_1 = "/v1/spines/sp1/episodes/1/boards/approve"
EPISODE_2 = "/v1/spines/sp1/episodes/2/boards/approve"


def _episode_1_redrawn(desk: Path, api: FakeApi) -> Path:
    board = desk / "ep01" / "boards" / "board-ep01-t1-v2.png"
    board.parent.mkdir(parents=True, exist_ok=True)
    board.write_bytes(png_bytes())
    api.routes[("GET", "/v1/spines/sp1/episodes/1/boards/exposure")] = {
        "boards": [{"set_index": 1, "mean_percent": 30.0}]
    }
    api.routes[("POST", EPISODE_1)] = {"ok": True}
    return board


def test_an_earlier_episode_s_redrawn_board_gets_its_yes_on_a_desk_written_ahead(
    desk: Path, api: FakeApi
) -> None:
    board = _episode_1_redrawn(desk, api)
    set_phase(desk, "wait_board", episode_ordinal=2)

    assert (
        produce_main(
            ["approve", "--desk", str(desk), "--gate", "board", "--episode", "1"]
        )
        == 0
    )

    assert api.posted(EPISODE_1) == [
        {"spine_version": "v5", "episode_ordinal": 1, "accept_dim": False}
    ]
    assert api.posted(EPISODE_2) == []
    take = episode_by_ordinal(load_series(desk), 1).takes[0]
    assert take.board.status == "approved" and board.name in str(take.board.path)
    state = load_production(desk)
    assert (state.episode_ordinal, state.phase) == (2, "wait_board")


def test_episode_is_refused_for_a_gate_other_than_pitch_or_board(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    code = produce_main(
        ["approve", "--desk", str(desk), "--gate", "script", "--episode", "1"]
    )

    assert code == 2
    assert "--episode is for --gate pitch or --gate board" in capsys.readouterr().err


def test_episode_zero_is_refused_never_the_current_episode(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _episode_1_redrawn(desk, api)
    set_phase(desk, "wait_board", episode_ordinal=2)

    code = produce_main(
        ["approve", "--desk", str(desk), "--gate", "board", "--episode", "0"]
    )

    assert code == 2 and "--episode is 1 or more" in capsys.readouterr().err
    assert api.posted(EPISODE_1) == [] and api.posted(EPISODE_2) == []
