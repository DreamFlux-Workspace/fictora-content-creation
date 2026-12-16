"""`calendar`: one PATCH to the story, any phase, no cascade; the server checks the values."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from cast_story import _story
from creation import episode_commands as ec
from creation import story_calendar_commands as scc
from fake_api import FakeApi


def _server(api: FakeApi, spine: dict[str, Any]) -> list[dict[str, Any]]:
    api.spine_doc = spine
    sent: list[dict[str, Any]] = []

    def patch(_m: str, _path: str, body: dict[str, Any] | None) -> Any:
        sent.append(body or {})
        return {**spine, "spine_version": "v_" + "e" * 16}

    api.routes[("PATCH", "/v1/spines/sp1")] = patch
    return sent


@pytest.mark.parametrize("approved", [False, True])
def test_the_flags_become_one_patch_with_no_cascade(
    desk: Path, api: FakeApi, approved: bool
) -> None:
    sent = _server(api, _story(approved=approved))
    out = io.StringIO()

    scc.run_calendar(
        desk,
        start_date="2005-06-09",
        time_cards="on",
        episode_numbers="off",
        gaps=["2=3"],
        days=["beat_episode_02_04=2"],
        out=out,
    )

    assert len(sent) == 1
    patch = sent[0]["patch"]
    assert patch["story_start_date"] == "2005-06-09"
    assert patch["time_cards"] is True
    assert patch["episode_numbers_on_screen"] is False
    assert patch["episodes"][0]["days_after_previous"] == 3
    assert patch["beats"] == [{"beat_id": "beat_episode_02_04", "story_day": 2}]
    assert not any("/cascade/" in path for _, path, *_ in api.calls)
    assert "Nothing is drawn, voiced or filmed again" in out.getvalue()


def test_no_flag_sends_nothing(desk: Path, api: FakeApi) -> None:
    sent = _server(api, _story(approved=True))

    with pytest.raises(ec.CommandStopped, match="nothing to set"):
        scc.run_calendar(desk)

    assert sent == []


@pytest.mark.parametrize("flag", ["2", "=3", "2=x", "two=3", "2=-1"])
def test_a_malformed_pair_is_stopped_before_sending(
    desk: Path, api: FakeApi, flag: str
) -> None:
    sent = _server(api, _story(approved=True))

    with pytest.raises(ec.CommandStopped, match="=NUMBER"):
        scc.run_calendar(desk, gaps=[flag])

    assert sent == []


@pytest.mark.parametrize(
    ("gaps", "days", "says"),
    [
        (["2=3", "2=4"], [], "twice"),
        ([], ["beat_a=1", "beat_a=2"], "twice"),
        (["1=3"], [], "episode 1"),
    ],
)
def test_duplicates_and_a_gap_on_episode_one_are_stopped_before_sending(
    desk: Path, api: FakeApi, gaps: list[str], days: list[str], says: str
) -> None:
    sent = _server(api, _story(approved=True))

    with pytest.raises(ec.CommandStopped, match=says):
        scc.run_calendar(desk, gaps=gaps, days=days)

    assert sent == []
