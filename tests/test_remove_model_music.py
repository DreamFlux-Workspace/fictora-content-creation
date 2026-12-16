"""Take the video model's music out of delivered HappyWan episodes: the server quotes, ``--confirm-spend`` starts.

The kit asks the server (fictora-drama ``remove-model-music``) for each episode's quote, prints it in plain
English, and starts nothing without ``--confirm-spend``. Nothing is filmed and the creator pays nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from creation import episode_commands
from creation.episode_commands import CommandStopped
from creation.ops.floor import init_series_desk
from creation.production_state import (
    ensure_production,
    load_production,
    save_production,
)
from creation.remove_model_music import run_remove_model_music
from fake_api import FakeApi, spine_fixture


def _path(episode: int) -> str:
    return f"/v1/spines/sp1/episodes/{episode}/remove-model-music"


def _quote(episode: int) -> dict[str, Any]:
    return {
        "state": "quote",
        "plan_id": f"mmr_{episode}",
        "episode_ordinal": episode,
        "house_usd": 0.23,
        "creator_tokens": 0,
        "message": f"This takes the video model's music out of the 4 takes of episode {episode} and lays our "
        "track under the episode. Nothing is filmed and you are charged nothing.",
    }


@pytest.fixture
def desk(tmp_path: Path) -> Path:
    path = init_series_desk(tmp_path, "Okihai", band="30s", episode_count=3)
    state = ensure_production(
        path,
        prompt="Doorstep deliveries.",
        preset_id="prime-time",
        preset_version="1",
        video_lane="minimax-h3",
    )
    state.spine_id = "sp1"
    save_production(path, state)
    return path


@pytest.fixture
def api(desk: Path, monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    fake = FakeApi(desk / "api", spine=spine_fixture())
    monkeypatch.setattr(
        episode_commands, "_desk_session", lambda d: (d, load_production(d), fake)
    )
    return fake


def _server(episodes: int) -> Any:
    def answer(_method: str, path: str, body: dict[str, Any]) -> Any:
        episode = int(path.split("/episodes/")[1].split("/")[0])
        if episode > episodes:
            return 404, {
                "error": {
                    "code": "episode_not_found",
                    "message": "That episode is not in this story.",
                }
            }
        if body.get("dry_run") is False:
            return 202, {
                "state": "started",
                "job_id": f"job_video_new{episode}",
                "plan_id": body["plan_id"],
            }
        return 200, _quote(episode)

    return answer


def _route(api: FakeApi, episodes: int) -> None:
    for episode in range(1, episodes + 2):
        api.routes[("POST", _path(episode))] = _server(episodes)


def test_without_confirm_spend_it_prints_the_quote_and_starts_nothing(
    desk: Path, api: FakeApi
) -> None:
    _route(api, 3)

    text = run_remove_model_music(desk, episodes=[2])

    assert api.posted(_path(2)) == [{}]
    assert "episode 2" in text and "about $0.23; the creator pays $0" in text
    assert "Nothing was started" in text and "--confirm-spend" in text


def test_confirm_spend_starts_the_quoted_plan(desk: Path, api: FakeApi) -> None:
    _route(api, 3)

    text = run_remove_model_music(desk, episodes=[2], confirm_spend=True)

    assert api.posted(_path(2)) == [{}, {"dry_run": False, "plan_id": "mmr_2"}]
    assert "Started (run job_video_new2)" in text and "Nothing was started" not in text


def test_all_asks_every_episode_until_the_story_has_no_more(
    desk: Path, api: FakeApi
) -> None:
    _route(api, 3)

    text = run_remove_model_music(desk, all_episodes=True, confirm_spend=True)

    assert [len(api.posted(_path(n))) for n in (1, 2, 3, 4)] == [2, 2, 2, 1]
    assert text.count("Started (run") == 3 and "no such episode" not in text


def test_a_refusal_is_said_in_the_servers_words_and_the_next_episode_still_runs(
    desk: Path, api: FakeApi
) -> None:
    _route(api, 2)
    api.routes[("POST", _path(1))] = (
        409,
        {
            "error": {
                "code": "music_card_unanswered",
                "message": "Answer this episode's music card first.",
            }
        },
    )

    text = run_remove_model_music(desk, episodes=[1, 2], confirm_spend=True)

    assert "Episode 1: not started" in text and "music_card_unanswered" in text
    assert api.posted(_path(1)) == [{}] and "Started (run job_video_new2)" in text


def test_no_episode_named_is_stopped_before_anything_is_sent(
    desk: Path, api: FakeApi
) -> None:
    with pytest.raises(CommandStopped, match="--all"):
        run_remove_model_music(desk)
    with pytest.raises(CommandStopped, match="1 or more"):
        run_remove_model_music(desk, episodes=[0])
    assert api.posted(_path(1)) == []


def test_music_is_sent_with_the_quote_and_the_start(desk: Path, api: FakeApi) -> None:
    _route(api, 1)

    run_remove_model_music(desk, episodes=[1], confirm_spend=True, music="none")

    assert api.posted(_path(1)) == [
        {"music": "none"},
        {"music": "none", "dry_run": False, "plan_id": "mmr_1"},
    ]


def test_the_feeling_and_few_cues_go_with_the_quote_and_the_start_and_the_servers_words_are_printed(
    desk: Path, api: FakeApi
) -> None:
    _route(api, 1)
    quote = {
        **_quote(1),
        "message": 'This lays our track in the feeling "quietly eerie", as a few short cues with silence between.',
    }
    asked = {"music": "ours", "feeling": "quietly eerie", "cue_density": "few"}

    def answer(_method: str, _path: str, body: dict[str, Any]) -> Any:
        if body.get("dry_run") is False:
            return 202, {"state": "started", "job_id": "job_video_new1"}
        return 200, quote

    api.routes[("POST", _path(1))] = answer

    text = run_remove_model_music(
        desk,
        episodes=[1],
        confirm_spend=True,
        music="ours",
        feeling="quietly eerie",
        few_cues=True,
    )

    assert api.posted(_path(1)) == [
        asked,
        {**asked, "dry_run": False, "plan_id": "mmr_1"},
    ]
    assert 'in the feeling "quietly eerie", as a few short cues' in text
