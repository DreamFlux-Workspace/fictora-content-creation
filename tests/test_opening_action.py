"""`--opening-action`: how an episode's first shot moves, sent on the draft (ep 1) and on `author` (ep 2 on).

Approved item #6: cell 1 often drew a still pose and the action came ~2.5 s in
(L-20261005-17). The server pins beat 1 and the board's first cell to the
human's opening action; the server takes it as an optional field.
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path

import pytest

from conftest import set_phase
from creation import episode_commands as ec
from creation import orchestrate
from creation.cli_config import (
    add_production_config_args,
    config_from_args,
    merge_config_from_args,
)
from creation.harness.stages_gated import draft_brief_hash, draft_request_body
from creation.opening_action import (
    OPENING_ACTION_LIMIT,
    OpeningActionRefused,
    clean_opening_action,
)
from creation.production_config import (
    ProductionConfig,
    load_production_config,
    save_production_config,
)
from fake_api import FakeApi

AUTHOR = ("POST", "/v1/spines/sp1/pilot-episodes/2/author")
DRAFTS = "/v1/prompt-video-authoring-drafts"
KICK = "Mina kicks the kitchen door open"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    add_production_config_args(parser)
    return parser


# --- the words ------------------------------------------------------------------------------


def test_the_action_is_one_line_blank_is_none_and_it_is_bounded() -> None:
    assert clean_opening_action("  Mina   kicks\nthe door ") == "Mina kicks the door"
    assert clean_opening_action("   ") is None
    assert clean_opening_action(None) is None
    assert clean_opening_action("a" * OPENING_ACTION_LIMIT)
    with pytest.raises(OpeningActionRefused, match="at most 200"):
        clean_opening_action("a" * (OPENING_ACTION_LIMIT + 1))


# --- episode 1: on the draft ------------------------------------------------------------------


def test_the_flag_is_kept_in_the_desk_config_and_a_rebind_without_it_keeps_it(
    tmp_path: Path,
) -> None:
    config = config_from_args(_parser().parse_args(["--opening-action", f"  {KICK} "]))
    assert config.opening_action == KICK
    save_production_config(tmp_path, config)
    assert load_production_config(tmp_path).opening_action == KICK
    assert config_from_args(_parser().parse_args([])).opening_action is None
    kept = merge_config_from_args(config, _parser().parse_args(["--language", "ja"]))
    assert kept.opening_action == KICK
    replaced = merge_config_from_args(
        config, _parser().parse_args(["--opening-action", "He runs"])
    )
    assert replaced.opening_action == "He runs"


def test_a_draft_without_one_is_byte_for_byte_the_old_body() -> None:
    old = draft_request_body(prompt="p", preset_id="x", preset_version="1")
    body = draft_request_body(
        prompt="p", preset_id="x", preset_version="1", opening_action=None
    )
    assert "opening_action" not in body
    assert draft_brief_hash(body) == draft_brief_hash(old), (
        "a changed hash would re-draft every existing desk"
    )
    sent = draft_request_body(
        prompt="p", preset_id="x", preset_version="1", opening_action=KICK
    )
    assert sent["opening_action"] == KICK


def _new_desk(desk: Path, api: FakeApi, action: str) -> None:
    save_production_config(desk, ProductionConfig(opening_action=action))
    api.spine_doc = {
        **api.spine_doc,
        "episode_summaries": api.spine_doc["episode_summaries"][:1],
    }
    api.routes[("POST", DRAFTS)] = {"plan_job_id": "job_plan", "spine_id": "sp1"}
    api.jobs["job_plan"] = {"status": "completed"}
    set_phase(desk, "new", spine_id=None)


def test_step_new_sends_the_opening_action_on_the_draft(
    desk: Path, api: FakeApi
) -> None:
    _new_desk(desk, api, KICK)

    orchestrate.run_step(desk)

    posted = api.posted(DRAFTS)
    assert posted and posted[0]["opening_action"] == KICK


# --- episode 2 on: on author --------------------------------------------------------------------


def _ready(api: FakeApi) -> None:
    api.routes[AUTHOR] = {"extension_job_id": "job_ext_2", "status": "queued"}
    api.jobs["job_ext_2"] = {"status": "completed"}


def test_author_sends_the_opening_action(desk: Path, api: FakeApi) -> None:
    _ready(api)

    ec.run_author(
        desk, episode=2, opening_action=" He slams  the phone down ", out=io.StringIO()
    )

    assert api.posted(AUTHOR[1]) == [
        {"spine_version": "v5", "opening_action": "He slams the phone down"}
    ]


def test_author_without_one_sends_the_old_body(desk: Path, api: FakeApi) -> None:
    _ready(api)

    ec.run_author(desk, episode=2, out=io.StringIO())

    assert api.posted(AUTHOR[1]) == [{"spine_version": "v5"}]


def test_author_refuses_an_overlong_action_before_anything_is_sent(
    desk: Path, api: FakeApi
) -> None:
    _ready(api)

    with pytest.raises(ec.CommandStopped, match="at most 200"):
        ec.run_author(desk, episode=2, opening_action="x" * 201, out=io.StringIO())

    assert api.posted(AUTHOR[1]) == []
