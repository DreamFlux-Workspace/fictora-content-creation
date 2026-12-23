"""Video models, their names and prices come from the server (Wan integration plan, section 5).

The kit keeps no list of models: ``--video-lane`` is checked against the
server's ``GET /v1/video-lanes``, price lines use the estimate's
``lane_label`` / ``take_line`` when the server sends them, a lane the kit's
table does not know is never priced with a local-table alarm, the thoughts
pre-check follows the server's ``locked_voices_required`` flag, and a
``409 video_lane_locked`` says the kit follows the server's model. Every new field is optional: an
older server gets today's behaviour.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from creation import prices
from creation.harness.http_util import api_error_text
from creation.orchestrate import lane_rate_words, price_estimate, video_lane_refusal
from creation.production_state import (
    ProductionState,
    load_production,
    save_production,
)
from creation.voice_mode import show_voices

CFG = SimpleNamespace(clip_duration_seconds=15, fallback_estimate_usd=None)
DAY = date(2026, 11, 4)

LANES = [
    {
        "lane_id": "minimax-h3",
        "label": "H3 Max Turbo",
        "servable": True,
        "default": True,
    },
    {"lane_id": "wan-3.0", "label": "Wan 3.0", "servable": True},
    {"lane_id": "later", "label": "Later", "servable": False, "note": "not ready"},
]


def _state(lane: str = "minimax-h3") -> ProductionState:
    return ProductionState(
        session_id="s",
        prompt="p",
        preset_id="pre",
        preset_version="1",
        video_lane=lane,
    )


def test_any_lane_the_server_lists_as_servable_is_accepted() -> None:
    assert video_lane_refusal("wan-3.0", LANES) is None
    assert video_lane_refusal("minimax-h3", LANES) is None


def test_a_lane_the_server_cannot_film_is_refused_with_the_usable_ones() -> None:
    refusal = video_lane_refusal("later", LANES) or ""
    assert "not available on this server yet (not ready)" in refusal
    assert "minimax-h3 (H3 Max Turbo), wan-3.0 (Wan 3.0)" in refusal
    unknown = video_lane_refusal("nope", LANES) or ""
    assert "'nope' is not one the server offers" in unknown


def test_no_lane_list_refuses_nothing_the_server_still_checks() -> None:
    assert video_lane_refusal("anything", None) is None


def _wan_estimate(**extra: Any) -> dict[str, Any]:
    return {
        "cost_estimate": {
            "priced_on": "2026-11-04",
            "video_endpoint_id": "kie/wan-3.0",
            "video_resolution": "480P",
            "takes": 1,
            "billed_seconds": 15,
            "usd_per_second": "0.04",
            "video_usd": "0.60",
            "total_usd": "0.60",
            **extra,
        }
    }


def test_the_servers_label_and_take_line_are_printed_for_any_model() -> None:
    state = _state("wan-3.0")
    estimate = _wan_estimate(
        lane_label="Wan 3.0", take_line="3 shots of 5 s at $0.04/s"
    )
    state.remember_server_lane(
        prices.server_lane(estimate), label=prices.server_lane_label(estimate)
    )

    usd, source, warnings = price_estimate(
        state, CFG, estimate, cast_count=2, takes=1, on=DAY
    )

    assert usd == 0.60 and warnings == []
    assert "Wan 3.0: 3 shots of 5 s at $0.04/s" in source
    assert "H3" not in source


def test_the_servers_label_names_the_rate_when_no_take_line_is_sent() -> None:
    state = _state("wan-3.0")
    estimate = _wan_estimate(lane_label="Wan 3.0")

    _, source, _ = price_estimate(state, CFG, estimate, cast_count=2, takes=1, on=DAY)

    assert "Wan 3.0 480P at $0.04/s" in source


def test_a_lane_the_table_does_not_know_is_quiet_without_server_dollars() -> None:
    state = _state("wan-3.0")
    state.remember_server_lane(None, label="Wan 3.0")

    usd, source, warnings = price_estimate(
        state,
        CFG,
        {"estimate_skipped": True, "detail": "busy"},
        cast_count=1,
        takes=1,
        on=DAY,
    )

    assert usd > 0
    assert source.startswith("no server price yet (Wan 3.0")
    assert len(warnings) == 1 and not warnings[0].startswith("!!")
    assert "The server's price for Wan 3.0 is unavailable right now" in warnings[0]
    assert lane_rate_words(state, on=DAY) == "Wan 3.0 (priced by the server)"


def test_an_h3_desk_without_server_dollars_still_warns_loudly() -> None:
    usd, _, warnings = price_estimate(
        _state(), CFG, {"estimate_skipped": True}, cast_count=1, takes=1, on=DAY
    )

    assert usd > 0
    assert warnings[0].startswith("!! SERVER ESTIMATE FAILED")


def test_the_server_label_is_saved_only_when_sent(tmp_path: Path) -> None:
    state = _state()
    save_production(tmp_path, state)
    assert "video_lane_label" not in (tmp_path / "production.json").read_text()

    state.remember_server_lane(None, label="Wan 3.0")
    save_production(tmp_path, state)
    assert load_production(tmp_path).video_lane_label == "Wan 3.0"


def test_a_locked_lane_refusal_says_the_kit_follows_the_servers_model_not_to_re_bind() -> (
    None
):
    body = {
        "error": {
            "code": "video_lane_locked",
            "message": "This story keeps its video model so voices and faces stay the same.",
            "details": {
                "requested": "wan-3.0",
                "requested_family": "wan_3_0",
                "filmed_family": "wan_3_0",
                "story_lane": "wan-3.0",
            },
        }
    }

    text = api_error_text(body)

    assert "keeps its video model so voices and faces stay the same." in text
    assert "filming again follows the server's model" in text
    assert "Do not re-bind the desk with --video-lane" in text


class _VoiceApi:
    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer

    def get_optional(self, path: str) -> tuple[int, Any]:
        return 200, self.answer


def test_the_thoughts_pre_check_follows_the_server_flag() -> None:
    spine = {"spine_id": "sp1"}

    older = show_voices(_VoiceApi({"voice_mode": "model"}), spine)
    told = show_voices(
        _VoiceApi({"voice_mode": "model", "locked_voices_required": False}), spine
    )

    assert older.thoughts_need_locked is True
    assert told.thoughts_need_locked is False


def test_a_show_the_server_says_needs_no_locked_voices_is_not_stopped_for_thoughts(
    tmp_path: Path, monkeypatch
) -> None:
    from creation import voice_mode
    from creation.voice_gate import voices_first_refusal
    from creation.voice_mode import ShowVoices

    spine = {
        "spine_id": "sp1",
        "cast": [{"cast_id": "c1", "name": "Mira"}],
        "episode_summaries": [{"inner_voice": [{"speaker_cast_id": "c1"}]}],
    }

    def ask(flag: bool):
        monkeypatch.setattr(
            voice_mode,
            "voices_for_film",
            lambda desk, run, spine: ShowVoices(
                "model", "show", thoughts_need_locked=flag
            ),
        )
        return voices_first_refusal(
            tmp_path, spine, episode=1, run=None, stage="plates"
        )  # type: ignore[arg-type]

    assert "Mira" in (ask(True) or "")
    assert ask(False) is None


def test_a_desk_with_no_lane_sends_none_and_the_server_picks() -> None:
    from creation.harness.stages_gated import draft_request_body

    body = draft_request_body(
        prompt="p", preset_id="x", preset_version="1", video_lane=None
    )
    assert "model_overrides" not in body
    pinned = draft_request_body(
        prompt="p", preset_id="x", preset_version="1", video_lane="wan-3.0"
    )
    assert pinned["model_overrides"] == {"video": "wan-3.0"}


def test_the_desk_follows_the_lane_the_server_reports() -> None:
    state = _state()
    state.video_lane = None

    assert state.remember_story_lane({"video_lane": None}) is False
    assert state.video_lane is None
    assert state.remember_story_lane({"video_lane": "wan-3.0"}) is True
    assert state.video_lane == "wan-3.0"
    assert state.remember_story_lane({"video_lane": "wan-3.0"}) is False
    state.remember_server_lane(("kie/wan-3.0", "480P"), label="Wan 3.0")
    assert state.remember_story_lane({"video_lane": "happywan"}) is True
    assert state.video_lane == "happywan"
    assert state.server_lane() is None and state.video_lane_label is None


def test_a_no_lane_desk_before_any_server_answer_is_server_priced_and_quiet() -> None:
    state = _state()
    state.video_lane = None

    assert lane_rate_words(state, on=DAY) == (
        "the server's default model (priced by the server)"
    )
    _, _, warnings = price_estimate(state, CFG, {}, cast_count=1, takes=1, on=DAY)
    assert not any(line.startswith("!!") for line in warnings)


def test_the_lane_probe_asks_as_the_desks_own_session(monkeypatch: Any) -> None:
    from creation import orchestrate

    seen: list[str] = []

    class Probe:
        def __init__(self, **kwargs: Any) -> None:
            seen.append(kwargs["session_id"])
            self.client = SimpleNamespace(close=lambda: None)

        def get_optional(self, path: str) -> tuple[int, Any]:
            return 200, LANES

    monkeypatch.setattr(orchestrate, "DramaApiRunSession", Probe)
    monkeypatch.setattr(
        orchestrate, "load_drama_api_credentials", lambda _r: ("b", "t")
    )
    monkeypatch.delenv("FICTORA_DRAMA_GENERATION_SESSION_ID", raising=False)

    orchestrate.fetch_video_lanes("desk-session-1")
    monkeypatch.setenv("FICTORA_DRAMA_GENERATION_SESSION_ID", "env-session")
    orchestrate.fetch_video_lanes()
    orchestrate.fetch_video_lanes("desk-session-1")

    assert seen == ["desk-session-1", "env-session", "desk-session-1"]


def test_a_new_desk_binds_the_operators_session_when_set(monkeypatch: Any) -> None:
    monkeypatch.setenv("FICTORA_DRAMA_GENERATION_SESSION_ID", " pick-me ")
    assert ProductionState.new_session_id("desk") == "pick-me"
    monkeypatch.delenv("FICTORA_DRAMA_GENERATION_SESSION_ID")
    assert ProductionState.new_session_id("desk").startswith("content-ops-desk-")


def test_a_show_the_server_moved_to_happywan_shows_its_labels_after_a_status_read(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from creation import orchestrate

    state = _state("wan-3.0")
    state.spine_id = "sp1"
    state.remember_server_lane(("kie/wan-3.0", "480P"), label="Wan 3.0")
    save_production(tmp_path, state)

    class _Run:
        client = SimpleNamespace(close=lambda: None)

        def spine(self, spine_id: str) -> dict[str, Any]:
            return {"video_lane": "happywan", "video_model_choice": "continue"}

    monkeypatch.setattr(orchestrate, "_open_run", lambda desk, st: _Run())

    text = orchestrate.status_message(tmp_path)

    assert text.startswith(
        "The server moved this show to HappyWan; the desk now follows it.\n"
    )
    saved = load_production(tmp_path)
    assert saved.video_lane == "happywan"
    assert lane_rate_words(saved, on=DAY) == "HappyWan (priced by the server)"
    estimate = _wan_estimate(lane_label="HappyWan")
    _, source, _ = price_estimate(saved, CFG, estimate, cast_count=2, takes=1, on=DAY)
    assert "HappyWan 480P at $0.04/s" in source
    assert "Wan 3.0" not in source
    assert "server moved" not in orchestrate.status_message(tmp_path)


def test_status_still_prints_when_the_server_cannot_be_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from creation import orchestrate

    state = _state("wan-3.0")
    state.spine_id = "sp1"
    save_production(tmp_path, state)

    def _no_server(desk: Path, st: Any) -> Any:
        raise RuntimeError("no service token")

    monkeypatch.setattr(orchestrate, "_open_run", _no_server)

    text = orchestrate.status_message(tmp_path)

    assert "spine=sp1" in text
    assert (
        "could not read the server's video lane: no service token"
        in capsys.readouterr().err
    )
    assert load_production(tmp_path).video_lane == "wan-3.0"


QUALITY_LANES = [
    {
        "lane_id": "happywan",
        "servable": True,
        "default": True,
        "qualities": [{"id": "standard"}, {"id": "full_1080p"}],
    },
    {"lane_id": "wan-3.0", "servable": True, "qualities": []},
]


def test_a_quality_the_lane_lists_is_accepted() -> None:
    from creation.orchestrate import video_quality_refusal

    assert video_quality_refusal("full_1080p", "happywan", QUALITY_LANES) is None
    assert video_quality_refusal("standard", None, QUALITY_LANES) is None


def test_a_quality_the_lane_does_not_list_is_refused_with_the_ones_it_does() -> None:
    from creation.orchestrate import video_quality_refusal

    text = video_quality_refusal("ultra", "happywan", QUALITY_LANES) or ""
    assert "standard, full_1080p" in text
    assert "no video quality choice" in (
        video_quality_refusal("standard", "wan-3.0", QUALITY_LANES) or ""
    )


def test_a_server_that_lists_no_qualities_refuses_a_quality_plainly() -> None:
    from creation.orchestrate import video_quality_refusal

    assert "doesn't offer" in (video_quality_refusal("standard", None, None) or "")
    assert "doesn't offer" in (
        video_quality_refusal("standard", "happywan", LANES) or ""
    )


def test_the_quality_travels_on_the_draft_beside_the_lane() -> None:
    from creation.harness.stages_gated import draft_request_body

    body = draft_request_body(
        prompt="p",
        preset_id="x",
        preset_version="1",
        video_lane="happywan",
        video_quality="full_1080p",
    )
    assert body["model_overrides"] == {
        "video": "happywan",
        "video_quality": "full_1080p",
    }
    plain = draft_request_body(prompt="p", preset_id="x", preset_version="1")
    assert "model_overrides" not in plain


def test_resolve_video_quality_refuses_before_anything_is_made(
    monkeypatch: Any,
) -> None:
    from creation import orchestrate

    monkeypatch.setattr(orchestrate, "fetch_video_lanes", lambda _s=None: QUALITY_LANES)
    assert orchestrate.resolve_video_quality(None, "happywan") is None
    assert orchestrate.resolve_video_quality("standard", "happywan") == "standard"
    with pytest.raises(RuntimeError, match="not offered"):
        orchestrate.resolve_video_quality("ultra", "happywan")
