"""``edit --frame --set`` may set optional visual_brief fields a saved frame leaves out."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from creation import episode_commands as ec
from creation.episode_commands import CommandStopped
from fake_api import FakeApi, capabilities_doc, spine_fixture


# --- a field the saved frame lacks, from the deploy's schema; every key checked first ---


def _brief_schema(*fields: str) -> dict[str, Any]:
    return capabilities_doc(frame_brief_fields=list(fields))


def _frame(api: FakeApi, frame_id: str = "frame_episode_01_02") -> dict[str, Any]:
    if api.spine_doc.get("approval_state") == "approved":
        api.spine_doc = spine_fixture(
            approved=False
        )  # before the script gate: a plain PATCH
        api.routes[("PATCH", "/v1/spines/sp1")] = {"spine_version": "v6"}
    return next(f for f in api.spine_doc["frames"] if f["frame_id"] == frame_id)


def _sent(api: FakeApi) -> list[tuple[str, str]]:
    return [(m, p) for m, p, _, _ in api.calls if m in {"PATCH", "POST"}]


def test_expression_cause_can_be_set_on_a_frame_that_lacks_it(
    desk: Path, api: FakeApi
) -> None:
    """A row that changes a face's mood names its cause (`--set expression_cause="..."`); the saved frame leaves it out."""

    brief = _frame(api)["visual_brief"]
    brief.pop("expression_cause", None)
    api.routes[("GET", "/v1/capabilities")] = _brief_schema(
        *brief, "expression_cause", "story_signs"
    )
    out = io.StringIO()

    ec.run_edit(
        desk,
        episode=1,
        frame="frame_episode_01_02",
        assignments=[
            ec.parse_assignment("expression_cause=the letter falls from her hand"),
            ec.parse_assignment("shot_scale=close up"),
        ],
        out=out,
    )

    (patch,) = [body["patch"] for m, _, body, _ in api.calls if m == "PATCH" and body]
    sent = patch["frames"][0]["visual_brief"]
    assert sent["expression_cause"] == "the letter falls from her hand"
    assert sent["shot_scale"] == "close up"


def test_a_schema_field_the_kit_does_not_know_is_still_settable(
    desk: Path, api: FakeApi
) -> None:
    brief = _frame(api)["visual_brief"]
    api.routes[("GET", "/v1/capabilities")] = _brief_schema(*brief, "weather_note")

    ec.run_edit(
        desk,
        episode=1,
        frame="frame_episode_01_02",
        assignments=[ec.parse_assignment("weather_note=light rain")],
        out=io.StringIO(),
    )

    (patch,) = [body["patch"] for m, _, body, _ in api.calls if m == "PATCH" and body]
    assert patch["frames"][0]["visual_brief"]["weather_note"] == "light rain"


def test_an_unknown_key_refuses_the_whole_command_and_sends_nothing(
    desk: Path, api: FakeApi
) -> None:
    brief = _frame(api)["visual_brief"]
    api.routes[("GET", "/v1/capabilities")] = _brief_schema(*brief, "expression_cause")

    with pytest.raises(CommandStopped) as stopped:
        ec.run_edit(
            desk,
            episode=1,
            frame="frame_episode_01_02",
            assignments=[
                ec.parse_assignment("shot_scale=close up"),
                ec.parse_assignment("expresion_cause=typo"),
                ec.parse_assignment("mood=sad"),
            ],
            out=io.StringIO(),
        )

    text = str(stopped.value)
    assert "no field 'expresion_cause', 'mood'" in text, text
    assert "Nothing was sent" in text
    assert _sent(api) == [], "all or nothing: not even shot_scale goes"


def test_without_edit_limits_every_absent_key_goes_to_the_server(
    desk: Path, api: FakeApi
) -> None:
    _frame(api)["visual_brief"].pop("expression_cause", None)
    api.routes[("GET", "/v1/capabilities")] = capabilities_doc()

    ec.run_edit(
        desk,
        episode=1,
        frame="frame_episode_01_02",
        assignments=[
            ec.parse_assignment("expression_cause=the door opens"),
            ec.parse_assignment("weather_note=light rain"),
        ],
        out=io.StringIO(),
    )

    (patch,) = [body["patch"] for m, _, body, _ in api.calls if m == "PATCH" and body]
    sent = patch["frames"][0]["visual_brief"]
    assert sent["expression_cause"] == "the door opens"
    assert sent["weather_note"] == "light rain"


def test_an_unlisted_field_is_refused_on_a_frame_and_nested_keys_stay_strict(
    desk: Path, api: FakeApi
) -> None:
    brief = _frame(api)["visual_brief"]
    api.routes[("GET", "/v1/capabilities")] = _brief_schema(*brief, "story_signs")

    with pytest.raises(CommandStopped, match="has no field 'story_sign'"):
        ec.run_edit(
            desk,
            episode=1,
            frame="frame_episode_01_02",
            assignments=[ec.parse_assignment("story_sign=[]")],
            out=io.StringIO(),
        )
    with pytest.raises(CommandStopped, match="has no field 'story_signs'"):
        ec.run_edit(
            desk,
            episode=1,
            frame="frame_episode_01_02",
            assignments=[ec.parse_assignment("subject_blocking.0.story_signs=[]")],
            out=io.StringIO(),
        )
    assert _sent(api) == []


def test_a_field_a_beat_lacks_is_still_refused(desk: Path, api: FakeApi) -> None:
    with pytest.raises(CommandStopped, match="has no field 'story_signs'"):
        ec.run_edit(
            desk,
            episode=1,
            beat="1",
            assignments=[ec.parse_assignment("story_signs=[]")],
            out=io.StringIO(),
        )
    assert _sent(api) == []
