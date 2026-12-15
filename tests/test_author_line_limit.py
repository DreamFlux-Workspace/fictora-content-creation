"""`author --line`: counted against the deploy's own limit when it says one; otherwise sent and the server answers."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from creation import episode_commands as ec
from creation.ops.state import load_series
from fake_api import FakeApi, capabilities_doc

AUTHOR = ("POST", "/v1/spines/sp1/pilot-episodes/2/author")


def _ready(api: FakeApi) -> None:
    api.routes[AUTHOR] = {"extension_job_id": "job_ext_2", "status": "queued"}
    api.jobs["job_ext_2"] = {"status": "completed"}


def test_a_line_over_the_limit_is_refused_before_anything_is_sent(
    desk: Path, api: FakeApi
) -> None:
    _ready(api)
    api.routes[("GET", "/v1/capabilities")] = capabilities_doc(direction_line_max=400)
    line = "x" * 401
    slots = len(load_series(desk).episodes)

    with pytest.raises(
        ec.CommandStopped,
        match=r"--line is 401 characters; the server takes at most 400 \(this deploy's capabilities\)",
    ):
        ec.run_author(desk, episode=2, direction={"line": line}, out=io.StringIO())

    assert api.posted(AUTHOR[1]) == []
    assert len(load_series(desk).episodes) == slots, "no desk slot is opened"


def test_a_deploy_that_raised_the_limit_takes_the_longer_line(
    desk: Path, api: FakeApi
) -> None:
    _ready(api)
    api.routes[("GET", "/v1/capabilities")] = capabilities_doc(direction_line_max=800)
    line = "y" * 650

    ec.run_author(desk, episode=2, direction={"line": line}, out=io.StringIO())

    assert api.posted(AUTHOR[1]) == [
        {"spine_version": "v5", "direction": {"line": line}}
    ]


def test_a_deploy_that_sends_no_edit_limits_gets_the_line_unchecked(
    desk: Path, api: FakeApi
) -> None:
    _ready(api)
    api.routes[("GET", "/v1/capabilities")] = capabilities_doc()
    line = "z" * 420

    ec.run_author(desk, episode=2, direction={"line": line}, out=io.StringIO())

    assert api.posted(AUTHOR[1])[0]["direction"] == {"line": line}


def test_a_short_line_within_the_limit_is_sent(desk: Path, api: FakeApi) -> None:
    _ready(api)
    api.routes[("GET", "/v1/capabilities")] = capabilities_doc(direction_line_max=400)

    ec.run_author(
        desk, episode=2, direction={"line": "Ren apologises."}, out=io.StringIO()
    )

    assert api.posted(AUTHOR[1])[0]["direction"] == {"line": "Ren apologises."}


def test_a_line_is_sent_when_the_capabilities_cannot_be_read(
    desk: Path, api: FakeApi
) -> None:
    _ready(api)
    api.routes[("GET", "/v1/capabilities")] = SystemExit("HTTP 404")
    line = "z" * 420

    ec.run_author(desk, episode=2, direction={"line": line}, out=io.StringIO())

    reads = [c for c in api.calls if c[:2] == ("GET", "/v1/capabilities")]
    assert len(reads) == 1
    assert api.posted(AUTHOR[1])[0]["direction"] == {"line": line}


def test_an_edit_limit_of_the_wrong_type_sends_the_line_unchecked(
    desk: Path, api: FakeApi
) -> None:
    _ready(api)
    api.routes[("GET", "/v1/capabilities")] = capabilities_doc(direction_line_max="800")
    line = "z" * 420

    ec.run_author(desk, episode=2, direction={"line": line}, out=io.StringIO())

    assert api.posted(AUTHOR[1])[0]["direction"] == {"line": line}
