"""Fast or Slow cut: asked for on the draft, switched on a finished episode; never sent to a server without it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import set_phase
from fake_api import FakeApi, capabilities_doc

from creation import cli_produce, orchestrate
from creation.harness.stages_gated import draft_brief_hash, draft_request_body
from creation.production_config import (
    ProductionConfig,
    load_production_config,
    save_production_config,
)
from creation.production_state import load_production

DRAFTS = "/v1/prompt-video-authoring-drafts"
SWITCH = "/v1/spines/sp1/episodes/ep_02/cut"
NO_CHOICE = "This server has no cut choice yet."


def _offer_cut(api: FakeApi) -> None:
    api.routes[("GET", "/v1/capabilities")] = {**capabilities_doc(), "cut_speed": True}


def _ready_to_draft(desk: Path, api: FakeApi, cut: str | None) -> None:
    save_production_config(desk, ProductionConfig(cut_speed=cut))
    api.spine_doc = {
        **api.spine_doc,
        "episode_summaries": api.spine_doc["episode_summaries"][:1],
    }
    api.routes[("POST", DRAFTS)] = {"plan_job_id": "job_plan", "spine_id": "sp1"}
    api.jobs["job_plan"] = {"status": "completed"}
    set_phase(desk, "new", spine_id=None)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeApi:
    """The server ``start`` and ``bind`` ask before anything is made."""

    fake = FakeApi(tmp_path / "probe")
    monkeypatch.setattr(orchestrate, "DramaApiRunSession", lambda **_: fake)
    monkeypatch.setattr(
        orchestrate, "load_drama_api_credentials", lambda _root: ("http://x", "t")
    )
    monkeypatch.setattr(
        cli_produce, "resolve_preset", lambda preset_id: (preset_id, "1")
    )
    monkeypatch.setattr(
        orchestrate, "resolve_preset", lambda preset_id: (preset_id, "2")
    )
    return fake


def _start(parent: Path, *extra: str) -> int:
    return cli_produce.main(
        ["start", "--series", "Cuts", "--prompt", "A door.", "--parent", str(parent)]
        + list(extra)
    )


def test_a_draft_without_a_cut_is_the_old_body_and_hash() -> None:
    old = draft_request_body(prompt="p", preset_id="x", preset_version="1")
    body = draft_request_body(
        prompt="p", preset_id="x", preset_version="1", cut_speed=None
    )
    assert "cut_speed" not in body
    assert body == old and draft_brief_hash(body) == draft_brief_hash(old)


def test_start_keeps_the_cut_for_the_draft(tmp_path: Path, server: FakeApi) -> None:
    _offer_cut(server)

    assert _start(tmp_path, "--cut", "slow") == 0

    desk = next(path for path in tmp_path.iterdir() if path.name != "probe")
    assert load_production_config(desk).cut_speed == "slow"


@pytest.mark.parametrize("cut", ["slow", "fast"])
def test_start_with_a_cut_on_an_older_server_makes_no_desk(
    tmp_path: Path,
    server: FakeApi,
    capsys: pytest.CaptureFixture[str],
    cut: str,
) -> None:
    assert _start(tmp_path, "--cut", cut) != 0

    assert f"{NO_CHOICE} Nothing was sent." in capsys.readouterr().err
    assert [path.name for path in tmp_path.iterdir()] == ["probe"]


@pytest.mark.parametrize("cut", ["slow", "fast"])
def test_the_draft_sends_the_cut_when_the_server_lists_it(
    desk: Path, api: FakeApi, cut: str
) -> None:
    _ready_to_draft(desk, api, cut)
    _offer_cut(api)

    orchestrate.run_step(desk)

    assert api.posted(DRAFTS)[0]["cut_speed"] == cut


def test_a_draft_with_no_cut_sends_none(desk: Path, api: FakeApi) -> None:
    _ready_to_draft(desk, api, None)
    _offer_cut(api)

    orchestrate.run_step(desk)

    assert "cut_speed" not in api.posted(DRAFTS)[0]


def test_step_stops_before_sending_a_cut_to_an_older_server(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _ready_to_draft(desk, api, "slow")

    assert cli_produce.main(["step", "--desk", str(desk)]) != 0

    assert f"{NO_CHOICE} Nothing was sent." in capsys.readouterr().err
    assert api.posted(DRAFTS) == []
    assert load_production(desk).phase == "new"


def test_bind_keeps_the_saved_cut_and_replaces_it_only_when_asked(
    desk: Path, server: FakeApi
) -> None:
    _offer_cut(server)
    set_phase(desk, "new", spine_id=None)
    bind = ["bind", "--desk", str(desk), "--prompt", "A door."]

    assert cli_produce.main([*bind, "--cut", "slow"]) == 0
    assert cli_produce.main(bind) == 0
    assert load_production_config(desk).cut_speed == "slow"
    assert cli_produce.main([*bind, "--cut", "fast"]) == 0
    assert load_production_config(desk).cut_speed == "fast"


def test_bind_refuses_a_cut_once_the_story_is_drafted(
    desk: Path, server: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _offer_cut(server)

    code = cli_produce.main(
        ["bind", "--desk", str(desk), "--prompt", "A door.", "--cut", "slow"]
    )

    assert code == 2
    assert "cut-speed" in capsys.readouterr().err
    assert load_production_config(desk).cut_speed is None


def _switch(desk: Path, *extra: str) -> int:
    return cli_produce.main(
        ["cut-speed", "--desk", str(desk), "--episode", "2", *extra]
    )


def _answer(status: str = "applied", state: str | None = "queued") -> dict[str, Any]:
    return {
        "status": status,
        "cut_speed": "slow",
        "previous_cut_speed": "fast",
        "scope": "episode",
        "message": "The server's own words.",
        "refinish": None if state is None else {"state": state},
    }


def test_switching_sends_the_choice_and_says_the_old_cut_keeps_playing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _offer_cut(api)
    api.routes[("POST", SWITCH)] = _answer()

    assert _switch(desk, "--cut", "slow") == 0
    assert _switch(desk, "--cut", "slow", "--whole-show") == 0

    assert api.posted(SWITCH) == [
        {"cut_speed": "slow", "scope": "episode"},
        {"cut_speed": "slow", "scope": "series"},
    ]
    keys = [key for method, path, _, key in api.calls if path == SWITCH]
    assert all(keys) and len(set(keys)) == 2
    out = capsys.readouterr().out
    assert "The server's own words." in out
    assert "The current cut keeps playing until the new one is ready." in out


def test_an_unchanged_episode_prints_only_the_servers_words(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _offer_cut(api)
    api.routes[("POST", SWITCH)] = _answer("unchanged", None)

    assert _switch(desk, "--cut", "slow") == 0

    assert capsys.readouterr().out.strip() == "The server's own words."


def test_switching_on_an_older_server_sends_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _switch(desk, "--cut", "slow") == 2

    assert f"{NO_CHOICE} Nothing was sent." in capsys.readouterr().err
    assert api.posted(SWITCH) == []


def test_a_refused_switch_prints_the_servers_reason(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _offer_cut(api)
    api.routes[("POST", SWITCH)] = (
        409,
        {"error": {"code": "busy", "message": "This episode is being filmed."}},
    )

    assert _switch(desk, "--cut", "fast") == 2

    err = capsys.readouterr().err
    assert "This episode is being filmed." in err and "Nothing was changed" in err
