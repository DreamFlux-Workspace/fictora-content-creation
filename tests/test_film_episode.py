"""Episode-scoped filming: film episode N alone, or only take K of it, against a fake API (request bodies asserted)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from conftest import set_phase, turbo_take_usd
from creation import episode_commands, orchestrate
from creation.episode_commands import CommandStopped, boards_waiting_line, run_film
from creation.harness.http_util import ApiRefused
from creation.harness import stages_gated as stages
from creation.harness.raw_video import set_index_of
from creation.ops.floor import (
    approve_board,
    init_series_desk,
    record_filmed,
    record_spend,
)
from creation.ops.state import episode_by_ordinal, load_series
from creation.ops.folder import next_versioned_path
from creation.post.desk import take_job_id, take_stored_url
from creation.production_state import (
    ensure_production,
    load_production,
    save_production,
)
from fake_api import FakeApi, openapi_doc, png_bytes, spine_fixture

VIDEO = "/v1/video-generations"
ESTIMATE = "/v1/spines/sp1/batches/estimate"


@pytest.fixture
def desk30(tmp_path: Path) -> Path:
    """A 30s desk (two takes an episode), episodes 1 and 2 on the desk, pointed at episode 2."""

    path = init_series_desk(tmp_path, "Closing Time", band="30s", episode_count=2)
    state = ensure_production(
        path,
        prompt="A shop at closing time.",
        preset_id="modern-romance",
        preset_version="2",
        # An H3 desk, like every desk made before the server picked the lane (4 Nov 2026).
        video_lane="minimax-h3",
    )
    state.spine_id = "sp1"
    state.episode_ordinal = 2
    state.phase = "complete"
    save_production(path, state)
    for episode in (1, 2):
        board = path / f"ep{episode:02d}" / "boards" / "board.png"
        board.parent.mkdir(parents=True, exist_ok=True)
        board.write_bytes(png_bytes())
        for take_id in ("t1", "t2"):
            approve_board(path, episode=episode, take_id=take_id, image=board)
    return path


@pytest.fixture
def api30(desk30: Path, monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    """The fake API for ``desk30``; downloads write a tiny file."""

    fake = FakeApi(desk30 / "ep02" / "api", spine=spine_fixture())
    monkeypatch.setattr(orchestrate, "_open_run", lambda _desk, _state: fake)
    monkeypatch.setattr(episode_commands, "_open_run", lambda _desk, _state: fake)

    def download(
        client: Any,
        url: str,
        directory: Path,
        stem: str,
        *,
        default_suffix: str = ".png",
    ) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        target = next_versioned_path(directory, stem, default_suffix)
        target.write_bytes(b"mp4")
        fake.events.append(("download", {"url": url, "path": str(target)}))
        return target

    monkeypatch.setattr(orchestrate, "download_to_versioned", download)
    return fake


def _take_two_of_episode_two(api: FakeApi) -> None:
    """The server films take 2 of episode 2 alone: one child."""

    api.routes[("POST", VIDEO)] = {"job_id": "job_video_9"}
    api.routes[("GET", "/v1/jobs/job_video_9")] = {
        "status": "completed",
        "progress": 100,
        "depends_on": ["job_take_e2t2"],
    }
    api.routes[("GET", "/v1/jobs/job_take_e2t2")] = {
        "status": "completed",
        "episode_ids": ["ep_02"],
        "relation": {"id": "scene_ep_02_set02"},
        "result": {"video": {"url": "https://r2.example/ep2-t2.mp4"}},
    }
    api.routes[("GET", "/v1/jobs/job_take_e2t2/take-facts")] = {
        "take_facts": {
            "endpoint_id": "minimax/h3-max/reference-to-video",
            "resolution": "768P",
            "duration_seconds": 15.0,
        }
    }


def _episode_two_filmed(api: FakeApi) -> None:
    api.routes[("POST", VIDEO)] = {"job_id": "job_video_7"}
    api.routes[("GET", "/v1/jobs/job_video_7")] = {
        "status": "completed",
        "progress": 100,
        "depends_on": ["job_a", "job_b"],
    }
    for job, index in (("job_a", 1), ("job_b", 2)):
        api.routes[("GET", f"/v1/jobs/{job}")] = {
            "status": "completed",
            "episode_ids": ["ep_02"],
            "relation": {"id": f"scene_ep_02_set0{index}"},
            "result": {"video": {"url": f"https://r2.example/ep2-t{index}.mp4"}},
        }
        api.routes[("GET", f"/v1/jobs/{job}/take-facts")] = {"take_facts": {}}


def _filmed_once(desk: Path, episode: int = 2) -> None:
    for take_id in ("t1", "t2"):
        record_filmed(desk, episode=episode, take_id=take_id)


CAUSE = "the ring leaves her hand before the line: move the drop after 'Not for me'"


# --- Price first ------------------------------------------------------------------------------------


def test_film_take_prices_that_one_take_and_films_nothing(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "priced_on": "2026-09-28", "takes": 1}
    }

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE)

    assert api30.posted(ESTIMATE) == [
        {"spine_version": "v5", "episode_ids": ["ep_02"], "reroll_take_index": 2}
    ]
    assert api30.posted(VIDEO) == []
    assert "only t2 of episode 2: about $1.20" in text
    assert (
        "; H3 Max Turbo 768P at $0.0" in text
        and "!! SERVER ESTIMATE FAILED" not in text
    )
    assert "episodes 1-1 are not filmed or booked again" in text
    assert load_production(desk30).pending == {}, "a price run records nothing"
    assert "--take t2" in text and "--confirm-spend" in text


def test_a_server_that_cannot_price_one_take_is_priced_from_the_table_for_one_take(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = SystemExit(
        "HTTP 422: validation_error: reroll_take_index: Extra inputs are not permitted"
    )

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE)

    assert f"about ${turbo_take_usd(15):.2f}" in text  # one take, not two
    assert "cannot price one take yet" in text
    assert "!! SERVER ESTIMATE FAILED (the server refused it: HTTP 422" in text


def test_a_film_estimate_that_names_r2v_without_dollars_is_priced_on_r2v(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {
            "video_endpoint_id": "minimax/h3-max/reference-to-video",
            "video_resolution": "768P",
        }
    }

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE)

    state = load_production(desk30)
    assert "about $1.20" in text
    assert state.server_lane() == ("minimax/h3-max/reference-to-video", "768P")
    assert "price table (H3 Max R2V, 15 s a take); H3 Max R2V 768P at $0.08/s" in text
    assert text.startswith("!! SERVER ESTIMATE FAILED")


def _server_spend(api: FakeApi, **spend: object) -> None:
    """What the server says the film was quoted and cost (fictora-drama ``kit_spend``)."""

    api.routes[("GET", "/v1/video-generations/job_video_9")] = {
        "status": "completed",
        "kit_spend": spend,
    }


def test_confirm_spend_films_in_one_call_and_warns_how_far_it_went_over(
    desk30: Path, api30: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _filmed_once(desk30)
    _take_two_of_episode_two(api30)
    _server_spend(
        api30,
        quoted_usd="1.14",
        cost_usd="1.56",
        cost_final=True,
        over_budget_usd="0.42",
    )

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert api30.posted(ESTIMATE) == [], (
        "no earlier price run, and none inside the call"
    )
    assert len(api30.posted(VIDEO)) == 1
    assert "Server quote: $1.14" in capsys.readouterr().err
    assert "⚠ Went over budget by $0.42 (quoted $1.14, cost $1.56)" in text
    assert "Server cost: $1.56 (quoted $1.14)." in text


def test_a_film_within_its_quote_prints_the_cost_and_no_warning(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    _take_two_of_episode_two(api30)
    _server_spend(api30, quoted_usd="1.14", cost_usd="1.14", cost_final=False)

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "Server cost: $1.14 (quoted $1.14); the server is still finishing" in text
    assert "Went over budget" not in text


def test_an_older_server_that_sends_no_quote_is_named(
    desk30: Path, api30: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _filmed_once(desk30)
    _take_two_of_episode_two(api30)

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "did not send a quote" in capsys.readouterr().err
    assert "Server cost" not in text


# --- The written cause -----------------------------------------------------------------------------


def test_a_second_render_needs_a_cause_and_try_again_is_not_one(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)

    with pytest.raises(CommandStopped, match="needs a written cause"):
        run_film(desk30, episode=2, take_id="t2")
    with pytest.raises(CommandStopped, match="does not name"):
        run_film(desk30, episode=2, take_id="t2", cause="Try again.")

    assert api30.posted(ESTIMATE) == [] and api30.posted(VIDEO) == []


def test_film_asks_the_server_which_boards_wait_never_the_desk(
    desk30: Path, api30: FakeApi
) -> None:
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "2.40", "takes": 2},
        "boards_waiting": [
            {
                "episode_ordinal": 1,
                "set_index": 2,
                "asset_id": "a",
                "review_state": "pending",
                "stale": False,
            },
            {
                "episode_ordinal": 1,
                "set_index": 1,
                "asset_id": "b",
                "review_state": "approved",
                "stale": True,
            },
        ],
    }

    with pytest.raises(CommandStopped) as stopped:
        run_film(desk30, episode=1)

    assert "ep01 t2 (pending), ep01 t1 (redrawn)" in str(stopped.value)
    assert "--gate board --episode 1" in str(stopped.value)
    assert api30.posted(VIDEO) == []


def test_a_board_the_server_approved_films_though_the_desk_never_recorded_its_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = init_series_desk(tmp_path, "Closing Time", band="30s", episode_count=2)
    state = ensure_production(path, prompt="p", preset_id="x", preset_version="1")
    state.spine_id = "sp1"
    save_production(path, state)
    fake = FakeApi(path / "ep02" / "api", spine=spine_fixture())
    fake.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }
    monkeypatch.setattr(episode_commands, "_open_run", lambda _desk, _state: fake)

    priced = run_film(path, episode=2, take_id="t1")

    assert "1.20" in priced
    assert len(fake.posted(ESTIMATE)) == 1 and fake.posted(VIDEO) == []


def test_a_malformed_waiting_board_is_skipped_never_a_crash() -> None:
    line = boards_waiting_line(
        [
            {"set_index": 1},
            {"episode_ordinal": "2"},
            "x",
            {"episode_ordinal": 3, "set_index": None},
        ],
        desk=Path("/d"),
    )

    assert line is not None and "ep03 a take (pending)" in line and "ep02" not in line
    assert boards_waiting_line(None, desk=Path("/d")) is None


def test_a_confirmed_film_the_server_refuses_for_boards_names_the_approve_command(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    body = {
        "error": {
            "code": "boards_not_approved_for_generation",
            "message": "pilot episode storyboards not approved for generation: 2",
            "details": {
                "episode_ordinals": [2],
                "boards": [
                    {
                        "episode_ordinal": 2,
                        "set_index": 2,
                        "asset_id": "a",
                        "review_state": "pending",
                    }
                ],
            },
        }
    }
    api30.routes[("POST", VIDEO)] = ApiRefused(
        "HTTP 422 boards_not_approved_for_generation", status=422, body=body
    )

    with pytest.raises(CommandStopped) as stopped:
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "ep02 t2 (pending)" in str(stopped.value)
    assert "--gate board --episode 2" in str(stopped.value)


# --- Film take K of episode N -----------------------------------------------------------------------


def test_film_take_k_sends_the_episode_the_take_and_a_fresh_seed_and_books_only_it(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    spend_before = episode_by_ordinal(load_series(desk30), 2).spend_usd

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    body = api30.posted(VIDEO)[0]
    assert body["episode_count"] == 2
    assert body["episode_ordinal"] == 2
    assert body["reroll_take_index"] == 2
    assert body["seed_attempt"] == 2
    assert body["authoring_mode"] == "reuse" and body["reuse_spine_id"] == "sp1"
    downloads = [
        payload["url"] for phase, payload in api30.events if phase == "download"
    ]
    assert downloads == ["https://r2.example/ep2-t2.mp4"]
    assert [
        p.name for p in (desk30 / "ep02" / "takes").glob("take-ep02-*-raw-v*.mp4")
    ] == ["take-ep02-t2-raw-v1.mp4"]
    slot = episode_by_ordinal(load_series(desk30), 2)
    t1, t2 = slot.takes
    assert (t1.filmed_count, t2.filmed_count) == (1, 2)
    assert t2.change_cause == CAUSE and t1.verdict == "pending"
    assert slot.spend_usd == pytest.approx(spend_before + 1.20)
    state = load_production(desk30)
    assert state.pending == {}
    assert state.server_lane() == (
        "minimax/h3-max/reference-to-video",
        "768P",
    )  # the lane the facts named
    assert "Filmed ep02 t2: 1 take(s), $1.20 booked" in text
    assert "Watch the new take in ep02/takes/take-ep02-t2-raw-v1.mp4." in text
    api_dir = desk30 / "ep02" / "api"
    assert (api_dir / "film-ep02-t2-s2-raw-scene-clips.json").is_file()
    assert not (
        api_dir / "17_raw_scene_clips.json"
    ).exists()  # the step's own record is never overwritten
    assert CAUSE in (desk30 / "ep02" / "run-notes.md").read_text(encoding="utf-8")


def test_a_second_refilm_of_the_same_take_moves_the_seed_again(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    record_filmed(desk30, episode=2, take_id="t2")  # t2 filmed twice already
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert api30.posted(VIDEO)[0]["seed_attempt"] == 3


def test_after_a_film_the_desk_reads_the_new_takes_clip_not_the_steps(
    desk30: Path, api30: FakeApi
) -> None:
    """L-20260929-8: finish / transcription read the clip ``film`` just saved."""

    _filmed_once(desk30)
    api_dir = desk30 / "ep02" / "api"
    api_dir.mkdir(parents=True, exist_ok=True)
    step_record = api_dir / "17_raw_scene_clips.json"
    step_record.write_text(
        json.dumps(
            {
                "coordinator_job_id": "job_video_1",
                "clips": [
                    {"job_id": "job_old_t1", "url": "https://r2.example/old-t1.mp4",
                     "relation_id": "scene_ep_02_set01", "set_index": 1, "episode_id": "ep_02"},
                    {"job_id": "job_old_t2", "url": "https://r2.example/old-t2.mp4",
                     "relation_id": "scene_ep_02_set02", "set_index": 2, "episode_id": "ep_02"},
                ],
            }
        ),
        encoding="utf-8",
    )  # fmt: skip
    earlier = time.time() - 600
    os.utime(step_record, (earlier, earlier))
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert take_stored_url(desk30, 2, "t2") == "https://r2.example/ep2-t2.mp4"
    assert take_job_id(desk30, 2, "t2") == "job_take_e2t2"
    # t1 was not re-filmed: still the step's clip (old desks keep reading the legacy name).
    assert take_stored_url(desk30, 2, "t1") == "https://r2.example/old-t1.mp4"


def test_a_desk_filmed_only_by_film_has_a_stored_url(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert not (desk30 / "ep02" / "api" / "17_raw_scene_clips.json").exists()
    assert take_stored_url(desk30, 2, "t2") == "https://r2.example/ep2-t2.mp4"
    # The film's only clip is t2's (board 2): never handed out as t1's by position.
    assert take_stored_url(desk30, 2, "t1") is None


def test_an_interrupted_film_picks_up_its_job_without_posting_again(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    state = load_production(desk30)
    state.pending["film-ep02-t2-s2"] = {"key": "k-1", "job_id": "job_video_9"}
    save_production(desk30, state)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert api30.posted(VIDEO) == []
    assert episode_by_ordinal(load_series(desk30), 2).takes[1].filmed_count == 2


def test_a_film_cut_off_after_collecting_resumes_its_job_and_books_once(
    desk30: Path, api30: FakeApi
) -> None:
    """L-20261005-8 / L-20261006-15: collecting raised the film count, so the
    next run picked a new seed, a new unit and key, and posted a second paid
    job; a retried download booked the take twice."""

    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    state = load_production(desk30)
    state.pending["film-ep02-t2-s2"] = {"key": "k-1", "job_id": "job_video_9"}
    save_production(desk30, state)
    # The cut-off run had already collected take 2: counted and booked.
    record_filmed(desk30, episode=2, take_id="t2")
    record_spend(
        desk30,
        episode=2,
        usd=0.60,
        take_id="t2",
        unit="take 15s",
        job_id="job_take_e2t2",
    )
    spent = load_series(desk30).spend_usd

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert api30.posted(VIDEO) == []
    series = load_series(desk30)
    assert episode_by_ordinal(series, 2).takes[1].filmed_count == 2
    assert series.spend_usd == pytest.approx(spent)
    assert "film-ep02-t2-s2" not in load_production(desk30).pending


def test_a_first_collect_books_the_take_with_its_job(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    takes = [
        entry
        for entry in load_series(desk30).spend_log
        if entry.unit.startswith("take")
    ]
    assert [entry.job_id for entry in takes] == ["job_take_e2t2"]


def _video_keys(api: FakeApi) -> list[str | None]:
    return [
        key for method, path, _, key in api.calls if method == "POST" and path == VIDEO
    ]


@pytest.mark.parametrize("failed", ["coordinator", "take"])
def test_a_failed_film_job_is_not_picked_up_again_the_next_film_starts_a_new_job(
    desk30: Path, api30: FakeApi, failed: str
) -> None:
    """L-20260930-7: a job that ended failed is over; the next film enrols afresh."""

    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    good_parent = api30.routes[("GET", "/v1/jobs/job_video_9")]
    good_child = api30.routes[("GET", "/v1/jobs/job_take_e2t2")]
    if failed == "coordinator":
        api30.routes[("GET", "/v1/jobs/job_video_9")] = {
            "status": "failed",
            "error": {"code": "provider_error", "message": "the provider refused"},
        }
    else:
        api30.routes[("GET", "/v1/jobs/job_take_e2t2")] = {
            "status": "failed",
            "error": {"code": "provider_error", "message": "the provider refused"},
        }

    with pytest.raises(SystemExit) as caught:
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "the provider refused" in str(caught.value.code)
    state = load_production(desk30)
    assert "film-ep02-t2-s2" not in state.pending
    assert state.attempts["film-ep02-t2-s2"] == 1
    assert episode_by_ordinal(load_series(desk30), 2).takes[1].filmed_count == 1

    api30.routes[("GET", "/v1/jobs/job_video_9")] = good_parent
    api30.routes[("GET", "/v1/jobs/job_take_e2t2")] = good_child
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    first, second = _video_keys(api30)
    assert first and second and first != second
    assert first.endswith("-film-ep02-t2-s2-a1") and second.endswith(
        "-film-ep02-t2-s2-a2"
    )
    assert episode_by_ordinal(load_series(desk30), 2).takes[1].filmed_count == 2


def test_a_poll_that_breaks_off_keeps_the_job_so_no_second_charge(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    api30.routes[("GET", "/v1/jobs/job_video_9")] = SystemExit(
        "HTTP 502 GET https://drama.example/v1/jobs/job_video_9: bad gateway"
    )

    with pytest.raises(SystemExit):
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    state = load_production(desk30)
    assert state.pending["film-ep02-t2-s2"]["job_id"] == "job_video_9"
    assert "film-ep02-t2-s2" not in state.attempts


# --- Film episode N alone ---------------------------------------------------------------------------


def test_film_episode_n_sends_episode_ordinal_and_no_take(
    desk30: Path, api30: FakeApi
) -> None:
    set_phase(desk30, "wait_spend")
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "2.40", "takes": 2}
    }
    text = run_film(desk30, episode=2)
    assert api30.posted(ESTIMATE) == [{"spine_version": "v5", "episode_ids": ["ep_02"]}]
    assert "episode 2 alone (2 take(s))" in text
    _episode_two_filmed(api30)

    run_film(desk30, episode=2, confirm_spend=True)

    body = api30.posted(VIDEO)[0]
    assert (body["episode_count"], body["episode_ordinal"]) == (2, 2)
    assert "reroll_take_index" not in body and "seed_attempt" not in body
    assert load_production(desk30).phase == "complete"


def test_a_desk_saved_on_wan_films_a_moved_story_with_no_lane_so_the_server_picks(
    desk30: Path, api30: FakeApi
) -> None:
    state = load_production(desk30)
    state.video_lane = "wan-3.0"
    save_production(desk30, state)
    api30.spine_doc = {
        **api30.spine_doc,
        "video_lane": "happywan",
        "video_model_choice": "continue",
    }
    set_phase(desk30, "wait_spend")
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "2.40", "takes": 2}
    }
    run_film(desk30, episode=2)
    _episode_two_filmed(api30)

    run_film(desk30, episode=2, confirm_spend=True)

    assert api30.posted(ESTIMATE) == [{"spine_version": "v5", "episode_ids": ["ep_02"]}]
    assert "model_overrides" not in api30.posted(VIDEO)[0]
    assert load_production(desk30).video_lane == "happywan"


# --- An older deploy --------------------------------------------------------------------------------


def test_an_older_deploy_is_refused_before_anything_is_sent(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("GET", "/openapi.json")] = openapi_doc(episode_ordinal=False)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    with pytest.raises(SystemExit) as caught:
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "does not film one episode alone yet" in str(caught.value.code)
    assert "episodes 1..2 again" in str(caught.value.code)
    assert api30.posted(VIDEO) == []


def test_an_unreadable_schema_and_an_older_servers_422_say_the_same_thing(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("GET", "/openapi.json")] = SystemExit("HTTP 404")
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    api30.routes[("POST", VIDEO)] = SystemExit(
        "HTTP 422: validation_error: body.episode_ordinal: Extra inputs are not permitted"
    )

    with pytest.raises(SystemExit) as caught:
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "does not film one episode alone yet" in str(caught.value.code)
    assert (
        len(api30.posted(VIDEO)) == 1
    )  # sent once, refused at admission, nothing filmed


def test_boards_not_approved_is_not_mistaken_for_an_old_deploy(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    api30.routes[("POST", VIDEO)] = SystemExit(
        "HTTP 422 POST https://drama.example/v1/video-generations: "
        "boards_not_approved_for_generation: pilot episode storyboards not approved for generation: 1 "
        '(details {"episode_ordinals": [1]}) [request req_e40fabe0cb454196bee8606841d81ac9]'
    )

    with pytest.raises(SystemExit) as caught:
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    text = str(caught.value.code)
    assert "boards_not_approved_for_generation" in text
    assert "does not film one episode alone yet" not in text


def test_episode_one_on_an_older_deploy_films_alone_without_the_field(
    desk30: Path, api30: FakeApi
) -> None:
    api30.routes[("GET", "/openapi.json")] = openapi_doc(episode_ordinal=False)
    spine = api30.spine_doc

    extra = stages.film_scope(api30, episode=1)
    body = stages.video_request_body(
        api30, spine=spine, prompt="p", preset_id="x", preset_version="1", episode=1
    )

    assert extra == {"episode_count": 1}
    assert body["episode_count"] == 1 and "episode_ordinal" not in body


def test_clips_of_another_episode_are_not_booked_and_are_said_out_loud(
    desk30: Path, api30: FakeApi
) -> None:
    api30.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk30, episode=2, take_id="t2")
    _take_two_of_episode_two(api30)
    api30.routes[("GET", "/v1/jobs/job_video_9")] = {
        "status": "completed",
        "progress": 100,
        "depends_on": ["job_ep1", "job_take_e2t2"],
    }
    api30.routes[("GET", "/v1/jobs/job_ep1")] = {
        "status": "completed",
        "episode_ids": ["episode_01"],
        "relation": {"id": "scene_episode_01_set01"},
        "result": {"video": {"url": "https://r2.example/ep1.mp4"}},
    }

    text = run_film(desk30, episode=2, take_id="t2", confirm_spend=True)

    assert "also filmed another episode: episode_01 (job_ep1)" in text
    assert episode_by_ordinal(load_series(desk30), 1).takes[0].filmed_count == 0


# --- The phase machine -----------------------------------------------------------------------------


def test_a_whole_episode_retry_films_with_a_fresh_seed(
    desk: Path, api: FakeApi
) -> None:
    record_filmed(desk, episode=1, take_id="t1")
    set_phase(
        desk,
        "ready_video",
        video_idempotency_suffix="-retry-abc",
        video_enrolled_suffix="",
    )
    api.routes[("POST", VIDEO)] = {"job_id": "job_video_1"}
    api.routes[("GET", "/v1/jobs/job_video_1")] = {
        "status": "completed",
        "progress": 100,
        "depends_on": ["job_take_a"],
    }
    api.routes[("GET", "/v1/jobs/job_take_a")] = {
        "status": "completed",
        "episode_ids": ["episode_01"],
        "relation": {"id": "scene_episode_01_set01"},
        "result": {"video": {"url": "https://r2.example/ep1.mp4"}},
    }
    api.routes[("GET", "/v1/jobs/job_take_a/take-facts")] = {"take_facts": {}}

    orchestrate.run_step(desk)

    body = api.posted(VIDEO)[0]
    assert (body["episode_count"], body["episode_ordinal"], body["seed_attempt"]) == (
        1,
        1,
        2,
    )
    assert "reroll_take_index" not in body


def test_a_japanese_show_films_with_its_spoken_language_and_locale_from_the_spine(
    desk30: Path, api30: FakeApi
) -> None:
    api30.spine_doc["spoken_language"] = "ja-JP"
    api30.spine_doc["locale"] = "en-US"
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    body = api30.posted(VIDEO)[0]
    assert body["spoken_language"] == "ja-JP", (
        "the take's coordinator must know the show is Japanese"
    )
    assert body["locale"] == "en-US", "subtitles stay English"


def test_a_filmed_take_says_who_is_on_screen_per_shot_when_the_facts_carry_it(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    facts = api30.routes[("GET", "/v1/jobs/job_take_e2t2/take-facts")]["take_facts"]
    facts["shots"] = [
        {"shot_index": 1, "start_seconds": 0.0, "end_seconds": 5.0,
         "people": {"count": 2, "named": ["cast_hana", "cast_ren"], "unnamed": 0}},
        {"shot_index": 2, "start_seconds": 5.0, "end_seconds": 15.0,
         "people": {"count": 1, "named": ["cast_ren"], "unnamed": 0}},
    ]  # fmt: skip

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "t2 on screen, per shot (take facts):" in text
    assert "shot 1 (0.00-5.00s): On screen: 2 people (Hana, Ren)" in text
    assert "shot 2 (5.00-15.00s): On screen: 1 person (Ren)" in text


def test_a_filmed_take_from_an_older_server_says_nothing_about_who_is_on_screen(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert "Filmed ep02 t2" in text and "On screen" not in text


# --- Take identity: a clip is filed under a take only when the kit knows which (#66 review) ---------


def test_a_one_take_re_film_whose_clip_has_no_take_number_is_filed_under_the_take_asked(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }
    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api30)
    api30.routes[("GET", "/v1/jobs/job_take_e2t2")].pop("relation")

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    t1, t2 = episode_by_ordinal(load_series(desk30), 2).takes
    assert (t1.filmed_count, t2.filmed_count) == (1, 2), "never t1 by position"
    api_dir = desk30 / "ep02" / "api"
    assert list(api_dir.glob("take-facts-ep02-t2-v*.json"))
    assert not list(api_dir.glob("take-facts-ep02-t1-v*.json"))
    assert "Not filed" not in text


def test_an_unnumbered_clip_the_request_cannot_place_is_refused_loudly_not_guessed(
    desk30: Path, api30: FakeApi
) -> None:
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "2.40", "takes": 2}
    }
    run_film(desk30, episode=2)
    api30.routes[("POST", VIDEO)] = {"job_id": "job_video_7"}
    # Two unnumbered clips for episode 2 and one for episode 1: the job's take order is not this
    # episode's, so neither clip can be placed.
    api30.routes[("GET", "/v1/jobs/job_video_7")] = {
        "status": "completed",
        "progress": 100,
        "depends_on": ["job_ep1", "job_a", "job_b"],
    }
    api30.routes[("GET", "/v1/jobs/job_ep1")] = {
        "status": "completed",
        "episode_ids": ["episode_01"],
        "relation": {"id": "scene_episode_01_set01"},
        "result": {"video": {"url": "https://r2.example/ep1.mp4"}},
    }
    for job in ("job_a", "job_b"):
        api30.routes[("GET", f"/v1/jobs/{job}")] = {
            "status": "completed",
            "episode_ids": ["ep_02"],
            "result": {"video": {"url": f"https://r2.example/{job}.mp4"}},
        }
        api30.routes[("GET", f"/v1/jobs/{job}/take-facts")] = {"take_facts": {}}

    text = run_film(desk30, episode=2, confirm_spend=True)

    t1, t2 = episode_by_ordinal(load_series(desk30), 2).takes
    assert (t1.filmed_count, t2.filmed_count) == (0, 0)
    assert not list((desk30 / "ep02" / "api").glob("take-facts-ep02-t*-v*.json"))
    assert "!! Not filed under any take" in text and "job_a" in text
    assert "no take number (set_index)" in text
    assert "NOT FILED" in (desk30 / "ep02" / "run-notes.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("clips", "asked", "foreign", "wanted"),
    [
        ([{"set_index": 2}], ["t2"], False, ["t2"]),
        ([{}], ["t2"], False, ["t2"]),
        ([{}, {}], ["t1", "t2"], False, ["t1", "t2"]),
        ([{}, {}], ["t1", "t2"], True, [None, None]),
        ([{}], ["t1", "t2"], False, [None]),
        ([{"set_index": 5}], ["t1", "t2"], False, [None]),
        ([{"set_index": 2}, {}], ["t1", "t2"], False, ["t2", None]),
    ],
)
def test_take_for_clip_uses_explicit_identity_only(
    clips: list[dict], asked: list[str], foreign: bool, wanted: list[str | None]
) -> None:
    got = [
        orchestrate.take_for_clip(clip, position, desk_takes=["t1", "t2"], asked=asked, clips=clips,
                                  foreign=foreign)[0]
        for position, clip in enumerate(clips, start=1)
    ]  # fmt: skip
    assert got == wanted


def test_a_refilm_price_names_the_free_edit_first_when_the_cause_reads_like_one(
    desk30: Path, api30: FakeApi
) -> None:
    """Salvage before re-filming (Gallery Heiress review, 12 Oct 2026): a double for a moment is a trim, not a re-film."""

    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "0.60", "priced_on": "2026-10-12", "takes": 1}
    }

    text = run_film(
        desk30, episode=2, take_id="t2", cause="same person rendered twice at shot 2"
    )

    assert "!! salvage first" in text and "trim --cut" in text, text
    assert api30.posted(VIDEO) == []
    plain = run_film(desk30, episode=2, take_id="t2", cause=CAUSE)
    assert "Salvage first:" in plain and "!! salvage first" not in plain


# --- Music feeling ----------------------------------------------------------------------------------

MUSIC = "/v1/spines/sp1/episodes/ep_02/music-feeling"


def test_film_prints_the_music_question_once_and_films_without_an_answer(
    desk30: Path, api30: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api30.routes[("GET", MUSIC)] = {
        "spine_id": "sp1", "spine_version": "v1", "episode_id": "ep_02",
        "line": "What should the music feel like?",
        "options": [
            {"kind": "suggested", "index": 0, "label": "Cold and tense", "description": "Low strings."},
            {"kind": "suggested", "index": 1, "label": "Quietly sad", "description": "A lone piano."},
            {"kind": "no_music", "index": None, "label": "No music", "description": None},
            {"kind": "own_words", "index": None, "label": "Something else…", "description": None},
        ],
        "answer": None, "answerable": True,
    }  # fmt: skip
    (desk30 / "ep02" / "api" / "03_spine.json").write_text(
        json.dumps(spine_fixture()), encoding="utf-8"
    )
    _filmed_once(desk30)
    _take_two_of_episode_two(api30)
    _server_spend(api30, quoted_usd="1.14", cost_usd="1.14", cost_final=True)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert len(api30.posted(VIDEO)) == 1, "filming goes ahead with no music answer"
    shown = capsys.readouterr().out
    assert shown.count("Music for episode 2: What should the music feel like?") == 1
    assert shown.index("1. Cold and tense") < shown.index("2. Quietly sad")
    assert shown.index("3. No music") < shown.index("4. Something else…")
    assert "Filming goes ahead either way" in shown
    paths = [path for method, path, _, _ in api30.calls if method == "GET"]
    assert paths.count(MUSIC) == 1
    assert paths.index(MUSIC) < paths.index("/v1/spines/sp1"), (
        "read before the film reads the spine: the first read writes the feelings and moves its version"
    )


def test_film_on_an_older_server_prints_no_music_question(
    desk30: Path, api30: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _filmed_once(desk30)
    _take_two_of_episode_two(api30)
    _server_spend(api30, quoted_usd="1.14", cost_usd="1.14", cost_final=True)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert len(api30.posted(VIDEO)) == 1
    assert "Music for episode" not in capsys.readouterr().out


def test_a_wan_refilm_estimate_shows_the_servers_recap_beside_the_price(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    recap = "Films shot 2 of 3 again; shots 1 and 3 stay as they are."
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1},
        "refilm_recap": recap,
    }

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE)

    lines = text.splitlines()
    price = next(
        i for i, line in enumerate(lines) if "only t2 of episode 2: about $1.20" in line
    )
    assert lines[price + 1] == recap
    assert api30.posted(VIDEO) == []


def test_an_estimate_without_a_recap_prints_as_before(
    desk30: Path, api30: FakeApi
) -> None:
    _filmed_once(desk30)
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 1}
    }

    text = run_film(desk30, episode=2, take_id="t2", cause=CAUSE)

    assert episode_commands.refilm_recap_lines({"refilm_recap": "  "}) == []
    assert "Films shot" not in text


# --- A Wan take is three shot clips, each filed under its take (Last Train to Kessel Yard, 4 Nov 2026) ---

WAN_FILM = json.loads(
    (Path(__file__).parent / "fixtures" / "wan_film_kessel_yard_ep01.json").read_text(
        encoding="utf-8"
    )
)


def _wan_film_of_episode_one(api: FakeApi) -> None:
    """The real Wan job: episode 1, two takes of three 5 s shots each, $0.20 a shot."""

    video_job = WAN_FILM["video_job_id"]
    api.routes[("POST", VIDEO)] = {"job_id": video_job}
    api.routes[("GET", f"/v1/jobs/{video_job}")] = WAN_FILM["parent"]
    for job_id, child in WAN_FILM["children"].items():
        api.routes[("GET", f"/v1/jobs/{job_id}")] = child
        api.routes[("GET", f"/v1/jobs/{job_id}/take-facts")] = WAN_FILM["take_facts"][
            job_id
        ]


def test_a_wan_film_files_each_shot_under_its_take_and_books_the_servers_price(
    desk30: Path, api30: FakeApi
) -> None:
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": WAN_FILM["server_cost_usd"], "takes": 2}
    }
    run_film(desk30, episode=1)
    _wan_film_of_episode_one(api30)

    text = run_film(desk30, episode=1, confirm_spend=True)

    assert "Not filed" not in text
    assert "Filmed episode 1: 2 take(s), $1.20 booked" in text
    t1, t2 = episode_by_ordinal(load_series(desk30), 1).takes
    assert (t1.filmed_count, t2.filmed_count) == (1, 1), (
        "one film per take, not per shot"
    )
    booked = {
        entry.job_id: (entry.take_id, entry.usd)
        for entry in load_series(desk30).spend_log
        if entry.job_id
    }
    jobs = WAN_FILM["parent"]["depends_on"]
    assert booked == {
        **{job: ("t1", 0.2) for job in jobs[:3]},
        **{job: ("t2", 0.2) for job in jobs[3:]},
    }
    takes = sorted(
        path.name for path in (desk30 / "ep01" / "takes").glob("take-ep01-*-raw*")
    )
    assert takes == [
        f"take-ep01-{take}-shot{shot}-raw-v1.mp4"
        for take in ("t1", "t2")
        for shot in (1, 2, 3)
    ]
    api_dir = desk30 / "ep01" / "api"
    assert len(list(api_dir.glob("take-facts-ep01-t1-v*.json"))) == 3
    assert len(list(api_dir.glob("take-facts-ep01-t2-v*.json"))) == 3
    assert "t2 (Take 2 · shot 3 of 3)" in text


def _wan_film_one_clip_per_take(api: FakeApi) -> None:
    video_job = WAN_FILM["video_job_id"]
    shots = WAN_FILM["parent"]["depends_on"]
    first_shots = [shots[0], shots[3]]
    api.routes[("POST", VIDEO)] = {"job_id": video_job}
    api.routes[("GET", f"/v1/jobs/{video_job}")] = {
        **WAN_FILM["parent"],
        "depends_on": first_shots,
    }
    for take, job_id in enumerate(first_shots, start=1):
        child = json.loads(json.dumps(WAN_FILM["children"][job_id]))
        child["relation"]["id"] = f"storyboard_sequence_episode_01_set{take:02d}"
        api.routes[("GET", f"/v1/jobs/{job_id}")] = child
        api.routes[("GET", f"/v1/jobs/{job_id}/take-facts")] = {
            "take_facts": {
                "job_id": job_id,
                "endpoint_id": "kie/wan/3-0-video",
                "lane": "kie/wan/3-0-video",
                "resolution": "480P",
                "duration_seconds": 15.0,
                "usd": 0.6,
            }
        }


def test_a_wan_take_filmed_as_one_clip_files_as_the_take_itself(
    desk30: Path, api30: FakeApi
) -> None:
    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 2}
    }
    run_film(desk30, episode=1)
    _wan_film_one_clip_per_take(api30)

    text = run_film(desk30, episode=1, confirm_spend=True)

    assert "Not filed" not in text
    assert "Filmed episode 1: 2 take(s), $1.20 booked" in text
    t1, t2 = episode_by_ordinal(load_series(desk30), 1).takes
    assert (t1.filmed_count, t2.filmed_count) == (1, 1)
    booked = [
        (entry.take_id, entry.usd, entry.unit)
        for entry in load_series(desk30).spend_log
        if entry.job_id
    ]
    assert booked == [("t1", 0.6, "take 15s"), ("t2", 0.6, "take 15s")]
    takes = sorted(
        path.name for path in (desk30 / "ep01" / "takes").glob("take-ep01-*-raw*")
    )
    assert takes == ["take-ep01-t1-raw-v1.mp4", "take-ep01-t2-raw-v1.mp4"]
    assert (
        "  t1: take job `job_video_scene_208a3d7e3e73ecd6a8ddcfda` (as the server priced it, $0.60)"
        in text
    )


def test_the_run_notes_and_desk_facts_say_which_vendor_filmed_each_take(
    desk30: Path, api30: FakeApi
) -> None:
    """The facts' endpoint_id is the frozen lane id; the server's ``vendor`` says fal or kie."""

    api30.routes[("POST", ESTIMATE)] = {
        "cost_estimate": {"total_usd": "1.20", "takes": 2}
    }
    run_film(desk30, episode=1)
    _wan_film_one_clip_per_take(api30)
    sent = {
        "t1": ("fal", "alibaba/wan-3.0/reference-to-video"),
        "t2": ("kie", "kie/wan/3-0-video"),
    }
    first_shots = [
        WAN_FILM["parent"]["depends_on"][0],
        WAN_FILM["parent"]["depends_on"][3],
    ]
    for (vendor, endpoint), job_id in zip(sent.values(), first_shots, strict=True):
        api30.routes[("GET", f"/v1/jobs/{job_id}/take-facts")]["take_facts"].update(
            vendor=vendor, vendor_endpoint_id=endpoint
        )

    text = run_film(desk30, episode=1, confirm_spend=True)

    assert (
        f"t1: take job `{first_shots[0]}`, filmed on fal at "
        "`alibaba/wan-3.0/reference-to-video` (as the server priced it, $0.60)"
    ) in text
    assert (
        f"t2: take job `{first_shots[1]}`, filmed on kie at "
        "`kie/wan/3-0-video` (as the server priced it, $0.60)"
    ) in text
    for take, (vendor, endpoint) in sent.items():
        saved = json.loads(
            (desk30 / "ep01" / "api" / f"take-facts-ep01-{take}-v1.json").read_text(
                encoding="utf-8"
            )
        )
        assert (saved["vendor"], saved["vendor_endpoint_id"]) == (vendor, endpoint)
        assert saved["endpoint_id"] == "kie/wan/3-0-video"


@pytest.mark.parametrize(
    ("relation_id", "take"),
    [
        ("storyboard_sequence_episode_01_set02", 2),
        ("storyboard_sequence_episode_01_set02_beat05", 2),
        ("storyboard_sequence_episode_01", None),
        ("storyboard_sequence_episode_01_set02_beat05_x", None),
    ],
)
def test_a_wan_shots_scene_id_names_its_take(
    relation_id: str, take: int | None
) -> None:
    assert set_index_of(relation_id) == take
