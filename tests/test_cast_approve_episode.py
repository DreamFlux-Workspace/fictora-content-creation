"""Every cast/approve call carries the episode the desk is working on."""

from __future__ import annotations

from pathlib import Path

from conftest import set_phase
from creation import orchestrate
from creation.harness.visual_first_ep1 import run_cast_look
from fake_api import FakeApi

APPROVE = "/v1/spines/sp1/cast/approve"


def _episodes(api: FakeApi) -> list[int]:
    return [body["episode_ordinal"] for body in api.posted(APPROVE) if body]


def test_the_first_plates_yes_sends_the_desks_episode(desk: Path, api: FakeApi) -> None:
    set_phase(desk, "wait_plates", episode_ordinal=1)
    api.routes[("POST", APPROVE)] = {"approved": True}

    orchestrate.approve_gate(desk, gate="plates")

    assert _episodes(api) == [1]


def test_the_visual_first_cast_look_approves_for_episode_one(api: FakeApi) -> None:
    api.routes[("POST", "/v1/spines/sp1/cast/enrol")] = {"job_id": "job_cast"}
    api.jobs["job_cast"] = {"job_id": "job_cast", "status": "completed"}
    api.routes[("POST", APPROVE)] = {"approved": True}

    run_cast_look(
        api,
        spine_id="sp1",
        prompt="A shop.",
        preset_id="modern-romance",
        preset_version="2",
    )

    assert _episodes(api) == [1]
