"""The story at a glance: printed from the server's route, silent when the route is missing."""

from __future__ import annotations

from typing import Any

import pytest

from creation import orchestrate
from creation.production_state import ProductionState, save_production
from creation.story_glance import glance_lines, print_story_glance

GLANCE: dict[str, Any] = {
    "title": "The Last Delivery",
    "logline": "A night courier keeps delivering parcels to an empty flat, until one is addressed to her.",
    "episode_seconds": 60,
    "planned_episode_count": 30,
    "total_minutes": 30.0,
    "show_length_minutes": 30,
    "parts": [
        {"part_id": "p1", "title": "Part 1", "name": "The empty flat", "first_episode": 1, "last_episode": 10,
         "line": "She finds the parcels are not random.", "state": "done"},
        {"part_id": "p2", "title": "Part 2", "name": "Who sends them", "first_episode": 11, "last_episode": 20,
         "line": "The senders close in.", "state": "now"},
        {"part_id": "p3", "title": "Part 3", "name": "The last parcel", "first_episode": 21, "last_episode": 30,
         "line": "She delivers the last one herself.", "state": "later"},
    ],
    "current_episode": 12,
    "next_episodes": [
        {"ordinal": 12, "line": "the newest label has her own name", "state": "now"},
        {"ordinal": 13, "line": "inside: her own keys", "state": "planned"},
    ],
    "made_episodes": [
        {"ordinal": n, "episode_id": f"e{n}", "line": f"line {n}", "part_id": "p1", "thumbnail_url": None}
        for n in range(1, 12)
    ],
    "episode_brief": {
        "ordinal": 12, "part_title": "Part 2", "part_name": "Who sends them",
        "must_land": "She reads the label and sees her own name.",
        "before": "She finds the empty flat's door ajar.", "after": "She hides the label from her boss.",
    },
    "plan_update": None,
    "words": {},
}


class _Run:
    def __init__(self, status: int, body: Any) -> None:
        self.status, self.body, self.asked = status, body, []

    def get_optional(self, path: str) -> tuple[int, Any]:
        self.asked.append(path)
        return self.status, self.body


def test_the_glance_prints_the_story_parts_and_what_the_episode_has_to_land(capsys) -> None:
    run = _Run(200, GLANCE)

    assert print_story_glance(run, "sp1", 12)

    assert run.asked == ["/v1/spines/sp1/story-glance?episode=12"]
    err = capsys.readouterr().err.splitlines()
    assert err[0] == "YOUR STORY · 30 episodes × 60 s · about 30 min"
    assert err[1].startswith("A night courier")
    assert "✓ Part 1  The empty flat  (Ep 1–10)  She finds the parcels are not random." in err
    assert "▶ Part 2  Who sends them  (Ep 11–20)  The senders close in." in err
    assert "· Part 3  The last parcel  (Ep 21–30)  She delivers the last one herself." in err
    assert "✓ Ep 1–11 made" in err
    assert "▶ Ep 12  the newest label has her own name" in err
    assert "· Ep 13  inside: her own keys" in err
    assert err[err.index("THIS EPISODE HAS TO LAND") + 1] == "She reads the label and sees her own name."
    assert "Before: She finds the empty flat's door ajar." in err


def test_the_servers_own_headings_replace_the_defaults() -> None:
    lines = glance_lines({**GLANCE, "words": {"land_heading": "MUST LAND", "story_heading": "THE SHOW"}})

    assert lines[0].startswith("THE SHOW · ")
    assert "MUST LAND" in lines
    assert "THIS EPISODE HAS TO LAND" not in lines


@pytest.mark.parametrize("status", [404, 405, 500])
def test_a_server_without_the_route_prints_nothing(status: int, capsys) -> None:
    assert not print_story_glance(_Run(status, {"detail": "Not Found"}), "sp1", 12)

    out = capsys.readouterr()
    assert out.out == out.err == ""


def test_a_lost_connection_or_odd_answer_prints_nothing(capsys) -> None:
    class _Down:
        def get_optional(self, path: str) -> tuple[int, Any]:
            raise OSError("no connection")

    assert not print_story_glance(_Down(), "sp1", 12)
    assert not print_story_glance(_Run(200, "<html>"), "sp1", 12)
    assert not print_story_glance(_Run(200, {"parts": [None]}), "sp1", 12)
    assert not print_story_glance(_Run(200, GLANCE), None, 12)
    out = capsys.readouterr()
    assert out.out == out.err == ""


def test_status_carries_the_glance_and_survives_a_missing_route(tmp_path, monkeypatch, capsys) -> None:
    state = ProductionState(
        session_id="s1", prompt="p", preset_id="pre", preset_version="1", spine_id="sp1", episode_ordinal=12
    )
    save_production(tmp_path, state)

    class _Spine(_Run):
        client = type("C", (), {"close": staticmethod(lambda: None)})()

        def spine(self, spine_id: str) -> dict[str, Any]:
            return {}

    monkeypatch.setattr(orchestrate, "_open_run", lambda desk, st: _Spine(200, GLANCE))
    text = orchestrate.status_message(tmp_path)
    assert "YOUR STORY · 30 episodes" in capsys.readouterr().out
    assert "spine=sp1" in text

    monkeypatch.setattr(orchestrate, "_open_run", lambda desk, st: _Spine(404, {}))
    assert "spine=sp1" in orchestrate.status_message(tmp_path)
    assert "YOUR STORY" not in capsys.readouterr().out
