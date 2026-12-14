"""``author`` refused because the previous episode's script waits for its yes says which yes to give."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fake_api import FakeApi, api_refused

from creation import episode_commands as ec
from creation.harness.http_util import ApiRefused

AUTHOR = "/v1/spines/sp1/pilot-episodes/3/author"


def _script_owed() -> ApiRefused:
    return ApiRefused(
        f"HTTP 409 POST {AUTHOR}: prior_episode_not_approved",
        status=409,
        body={
            "error": {
                "code": "prior_episode_not_approved",
                "message": "Approve episode 2's script before writing episode 3.",
                "details": {
                    "blocking_episode_ordinal": 2,
                    "missing_gate": "episode_script_approval",
                },
            }
        },
    )


def test_author_names_the_script_yes_it_waits_for(desk: Path, api: FakeApi) -> None:
    api.routes[("POST", AUTHOR)] = _script_owed()

    with pytest.raises(ec.CommandStopped) as stopped:
        ec.run_author(desk, episode=3, keep_voices=True, out=io.StringIO())

    assert str(stopped.value) == (
        f"approve episode 2's script first (`fictora-produce approve --desk {desk} --gate script` "
        "with the desk on episode 2), then write episode 3. Nothing was written."
    )


def test_another_refusal_is_left_as_the_server_said_it() -> None:
    assert (
        ec.unapproved_prior_episode(
            api_refused(409, "invalid_extension_ordinal", AUTHOR)
        )
        is None
    )
    assert ec.unapproved_prior_episode(_script_owed()) == 2
