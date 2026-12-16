from __future__ import annotations

from pathlib import Path

import pytest

from conftest import set_phase
from creation import orchestrate
from creation.episode_commands import CommandStopped, run_film
from creation.harness.http_util import ApiRefused
from creation.production_state import load_production
from fake_api import FakeApi
from test_film_episode import (
    CAUSE,
    ESTIMATE,
    VIDEO,
    _filmed_once,
    _take_two_of_episode_two,
)
import test_film_episode as film_tests
from test_single_frame_start import _ep1_take

desk30 = film_tests.desk30
api30 = film_tests.api30

NOT_CONFIRMED = ApiRefused(
    "HTTP 409 POST https://drama.example/v1/video-generations: film_spend_not_confirmed",
    status=409,
    body={"error": {"code": "film_spend_not_confirmed", "message": "no yes"}},
)
PLAIN_LINE = (
    "The server wants an explicit yes for this paid film. Re-run with --confirm-spend."
)


def _priced_take_two(desk: Path, api: FakeApi) -> None:
    _filmed_once(desk)
    api.routes[("POST", ESTIMATE)] = {"cost_estimate": {"total_usd": "1.20"}}
    run_film(desk, episode=2, take_id="t2", cause=CAUSE)
    _take_two_of_episode_two(api)


def test_film_with_the_spend_yes_sends_the_field(desk30: Path, api30: FakeApi) -> None:
    _priced_take_two(desk30, api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    (body,) = api30.posted(VIDEO)
    assert body["spend_confirmed"] is True


def test_film_without_the_spend_yes_posts_nothing(desk30: Path, api30: FakeApi) -> None:
    _priced_take_two(desk30, api30)

    run_film(desk30, episode=2, take_id="t2", cause=CAUSE)

    assert api30.posted(VIDEO) == []


def test_step_with_the_spend_yes_sends_the_field(desk: Path, api: FakeApi) -> None:
    set_phase(desk, "wait_spend", estimate_usd=1.2)
    _ep1_take(api)

    orchestrate.run_step(desk, confirm_spend=True)

    (body,) = api.posted(VIDEO)
    assert body["spend_confirmed"] is True


def test_a_plain_step_on_a_retried_video_sends_no_field(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "ready_video", estimate_usd=1.2)
    _ep1_take(api)

    orchestrate.run_step(desk)

    (body,) = api.posted(VIDEO)
    assert "spend_confirmed" not in body


def test_a_retried_video_step_with_the_spend_yes_sends_the_field(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "ready_video", estimate_usd=1.2)
    _ep1_take(api)

    orchestrate.run_step(desk, confirm_spend=True)

    (body,) = api.posted(VIDEO)
    assert body["spend_confirmed"] is True


def test_film_says_it_plainly_and_never_sends_again(
    desk30: Path, api30: FakeApi
) -> None:
    _priced_take_two(desk30, api30)
    api30.routes[("POST", VIDEO)] = NOT_CONFIRMED

    with pytest.raises(CommandStopped) as caught:
        run_film(desk30, episode=2, take_id="t2", cause=CAUSE, confirm_spend=True)

    assert str(caught.value) == PLAIN_LINE
    assert len(api30.posted(VIDEO)) == 1


def test_step_says_it_plainly_and_never_sends_again(desk: Path, api: FakeApi) -> None:
    set_phase(desk, "wait_spend", estimate_usd=1.2)
    _ep1_take(api)
    api.routes[("POST", VIDEO)] = NOT_CONFIRMED

    with pytest.raises(RuntimeError) as caught:
        orchestrate.run_step(desk, confirm_spend=True)

    assert str(caught.value) == PLAIN_LINE
    assert len(api.posted(VIDEO)) == 1
    state = load_production(desk)
    assert state.phase == "wait_spend" and state.video_enrolled_suffix is None
