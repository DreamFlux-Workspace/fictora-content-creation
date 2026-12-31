"""Desk orchestration over the hosted Drama API.

One phase machine per desk, pointed at one episode at a time
(``production.json`` ``episode_ordinal``). Episode 1 runs the visual-first
order: draft (episode 1 alone) -> cast plates -> script -> boards -> estimate
-> take. Episode 2 on is written with ``author --episode N`` (see
:mod:`creation.episode_commands`), which points the machine at that episode
with its lines waiting at the script gate; the rest of the loop is the same.
"""

from __future__ import annotations

import glob
import json
import re
import shlex
import io
import sys
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

import httpx

from creation.capabilities import CUT_SPEED, NO_CUT_CHOICE, offers
from creation.plate_traits_print import plate_traits_text, wait_for_plate_traits
from creation.authoring_warnings import authoring_warnings, for_episode, warning_lines
from creation.brief_lines import brief_vs_spine_lines
from creation.story_objects import (
    cast_owing_plates,
    object_picture_urls,
    objects_owing_approval,
    objects_to_draw,
    ObjectPriceUnreadable,
    server_objects_owed,
    owed_digest,
)
from creation.new_cast import (
    cast_owing_pictures,
    cast_without_pictures,
    pictures_waiting_for_yes,
    server_pictures_owed,
    cast_stop_message,
)
from creation.desk_media_urls import (
    board_urls_for_episode,
    cast_plate_pairs,
    drawn_cast_rows,
)
from creation.film_spend import cost_lines, read_kit_spend
from creation.harness import stages_gated as stages
from creation.harness.credentials import load_drama_api_credentials
from creation.harness.raw_video import (
    STEP_RAW_CLIPS,
    episode_clips,
    fetch_take_facts,
    wait_for_raw_scene_clips,
)
from creation.harness.run_context import save_run_meta
from creation.harness.session import DramaApiRunSession
from creation.harness.visual_first_ep1 import (
    approve_episode_boards,
    measure_board_exposure,
)
from creation.left_out import left_out_lines
from creation.look_gate import look_gate_refusal
from creation.narrator_cast import NarratorQuestionOpen, settle_narrators
from creation.media_fetch import download_to_versioned
from creation.picture_refresh import record_source, refresh_changed_pictures
from creation.note_outfit import description_notices
from creation.ops.floor import (
    approve_board,
    approve_series_gate,
    record_estimate,
    record_filmed,
    record_spend,
    set_take_lines,
    take_job_booked,
)
from creation.ops.floor import approve_script as record_script_gate
from creation.ops.luma import measure_board_luma
from creation.ops.notes import append_run_note
from creation.ops.state import (
    episode_by_ordinal,
    load_series,
    save_series,
    series_path,
    spine_take_seconds,
    sync_take_slots_to_spine,
)
from creation.plan_prompt import (
    _without_kit_directive,
    plan_prompt,
    narrator_warning,
)
from creation.picture_checks import (
    board_picture_check_lines,
    plate_picture_check_lines,
    take_picture_check_lines,
)
from creation.post.take_facts import (
    cast_names_from,
    save_take_facts,
    shot_people_lines,
    take_head,
    take_vendor_note,
)
from creation.prices import (
    fal_billing_day,
    H3_MAX_R2V_ENDPOINT,
    H3_MAX_TURBO_I2V_ENDPOINT,
    H3_RESOLUTION,
    STILL_USD,
    envelope_usd,
    known_lane,
    lane_endpoint,
    lane_label,
    lane_take_usd,
    reference_images_ceiling,
    server_lane,
    server_lane_label,
    server_take_line,
    take_facts_usd,
    take_usd,
    video_usd_per_second,
)
from creation.production_config import (
    SERVER_HOUSE_CAPTION_STYLE,
    load_production_config,
    save_production_config,
    server_caption_style,
)
from creation.production_state import (
    ProductionState,
    api_dir_for_episode,
    ensure_production,
    env_session_id,
    load_production,
    paid_key_prefix,
    production_path,
    save_production,
)
from creation.touch_and_side import one_sided_side_lines, touch_owner_heads_up

from creation.spine_view import (
    beats_by_take,
    board_assets,
    board_inputs,
    episode_id_for,
    frames_by_set,
    named_cast_stop,
    frames_digest,
    script_lines,
    edge_duplicate_risk_lines,
    extra_lookalike_lines,
    shot_list_lines,
    spoken_lines,
)
from creation.harness_rules import (
    film_stop_message,
    hands_on_sound_lines,
    hook_mouth_stop,
    locked_camera_line,
    staging_contradiction_lines,
)
from creation import line_fit
from creation.hook_line import gate_hook_line_lines
from creation.pitch_card import carry_before_paid_step
from creation.staging_notices import staging_notice_lines
from creation.story_glance import print_story_glance
from creation.stranded_voice import explain_film_refusal, stranded_preflight
from creation.stylised_only import BriefNoticePause
from creation.music_feeling import film_lines as music_feeling_film_lines
from creation.voice_gate import film_refusal as voices_film_refusal
from creation.voice_mode import next_take_voices_line
from creation.harness.http_util import ConnectionDropped, voices_hold_text
from creation.rules_epoch import is_legacy
from creation.voice_gate import gate_text as voices_gate_text
from creation.voice_gate import pending_for_film as voices_pending_for_film
from creation.voice_gate import voices_first_refusal


#: Phases whose ``step`` pays for drawings (cast plates, boards): held while a drawn look frame awaits its yes.
PAID_DRAWING_PHASES = frozenset({"ready_cast_enrol", "ready_boards_enrol"})


@dataclass(frozen=True)
class StepResult:
    """Outcome of one orchestrator step."""

    phase: str
    message: str
    paths: tuple[str, ...] = ()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _episode_dir(desk: Path, ordinal: int) -> Path:
    return desk / f"ep{ordinal:02d}"


def _note(ep_dir: Path, body: str) -> None:
    if (ep_dir / "run-notes.md").is_file():
        append_run_note(ep_dir, body)


PRESETS_PATH = "/v1/art-style-presets"
"""Published Art Style Preset catalog (``{"presets": [{preset_id, version, label, scope, status}]}``)."""


def fetch_preset_rows() -> list[dict[str, Any]]:
    """Read the preset catalog from the API. One authenticated GET; spends nothing.

    Returns
    -------
    list[dict[str, Any]]
        Raw ``presets`` rows: every version, tenant rows still uploading included.
    """

    base, token = load_drama_api_credentials(_repo_root())
    probe = DramaApiRunSession(base_url=base, token=token, out_dir=_repo_root())
    try:
        return list(probe.get(PRESETS_PATH).get("presets") or [])
    finally:
        probe.client.close()


def _version_key(row: dict[str, Any]) -> tuple[int, ...]:
    parts = []
    for piece in str(row.get("version") or "0").split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def _ready(row: dict[str, Any]) -> bool:
    """Global rows carry no status; a tenant row is usable only once ``published``."""

    return row.get("status") in (None, "", "published")


def preset_catalog(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split catalog rows into usable presets and tenant presets not ready yet, newest version each.

    Parameters
    ----------
    rows
        ``GET /v1/art-style-presets`` ``presets`` rows.

    Returns
    -------
    tuple[list[dict[str, Any]], list[dict[str, Any]]]
        ``(ready, not_ready)``, each one row per ``preset_id`` sorted by id.
    """

    newest: dict[tuple[bool, str], dict[str, Any]] = {}
    for row in rows:
        pid = str(row.get("preset_id") or "")
        if not pid:
            continue
        key = (_ready(row), pid)
        if key not in newest or _version_key(row) > _version_key(newest[key]):
            newest[key] = row
    ready = [newest[k] for k in sorted(newest) if k[0]]
    ready_ids = {str(r["preset_id"]) for r in ready}
    waiting = [newest[k] for k in sorted(newest) if not k[0] and k[1] not in ready_ids]
    return ready, waiting


def published_preset_lines() -> list[str]:
    """Read the catalog and format it for ``fictora-produce presets``."""

    return preset_lines(fetch_preset_rows())


def preset_lines(rows: list[dict[str, Any]]) -> list[str]:
    """Format the catalog for ``fictora-produce presets``: one line per preset.

    Parameters
    ----------
    rows
        ``GET /v1/art-style-presets`` ``presets`` rows.

    Returns
    -------
    list[str]
        ``id  version  label``; tenant presets not ready yet are marked.
    """

    ready, waiting = preset_catalog(rows)
    if not ready and not waiting:
        return ["No presets are published."]
    width = max(len(str(r["preset_id"])) for r in (*ready, *waiting))
    out = [
        f"{str(r['preset_id']):<{width}}  {r.get('version') or '?':<8}  {r.get('label') or ''}".rstrip()
        for r in ready
    ]
    out += [
        f"{str(r['preset_id']):<{width}}  {r.get('version') or '?':<8}  {r.get('label') or ''}"
        f"  (not ready: {r.get('status')})"
        for r in waiting
    ]
    return out


def _pick_preset(rows: list[dict[str, Any]], preset_id: str) -> tuple[str, str]:
    ready, waiting = preset_catalog(rows)
    for row in ready:
        if row["preset_id"] == preset_id:
            return str(row["preset_id"]), str(row["version"])
    valid = ", ".join(str(r["preset_id"]) for r in ready) or "none"
    for row in waiting:
        if row["preset_id"] == preset_id:
            raise RuntimeError(
                f"preset {preset_id!r} is not ready yet (status {row.get('status')}). "
                f"Published presets: {valid}. List them with: uv run fictora-produce presets"
            )
    raise RuntimeError(
        f"preset not published: {preset_id!r}. Published presets: {valid}. "
        "List them with: uv run fictora-produce presets"
    )


def resolve_preset(preset_id: str) -> tuple[str, str]:
    """Check a preset id against the published catalog and pin its newest version.

    Parameters
    ----------
    preset_id
        Operator's ``--preset-id``.

    Returns
    -------
    tuple[str, str]
        ``(preset_id, version)``.

    Raises
    ------
    RuntimeError
        When the id is not published (the message lists the published ids).
    """

    return _pick_preset(fetch_preset_rows(), preset_id)


VIDEO_LANES_PATH = "/v1/video-lanes"
"""The server's video models (``[{lane_id, label, note, servable, default, endpoint_ids}]``)."""


def fetch_video_lanes(session_id: str | None = None) -> list[dict[str, Any]] | None:
    """Read the server's video lane list. One authenticated GET; spends nothing.

    Asks as ``session_id``, else the operator's ``FICTORA_DRAMA_GENERATION_SESSION_ID``.

    Parameters
    ----------
    session_id
        The desk session to ask as; ``None`` for the operator's env session or a fresh one.

    Returns
    -------
    list[dict[str, Any]] | None
        The rows, or ``None`` when the server could not list them (an older
        deploy, a refusal, or no connection): the server still checks the lane
        when the story is made.
    """

    base, token = load_drama_api_credentials(_repo_root())
    probe = DramaApiRunSession(
        base_url=base,
        token=token,
        out_dir=_repo_root(),
        session_id=session_id or env_session_id(),
    )
    try:
        status, body = probe.get_optional(VIDEO_LANES_PATH)
    except httpx.TransportError:
        return None
    finally:
        probe.client.close()
    if not 200 <= status < 300 or not isinstance(body, list):
        return None
    return [row for row in body if isinstance(row, dict)]


def video_lane_refusal(lane_id: str, rows: list[dict[str, Any]] | None) -> str | None:
    """Why the server would not film ``lane_id``, from its own lane list; ``None`` when it would.

    The kit keeps no list of models: a lane the server lists as servable is
    accepted, whatever its id. With no list (``None``: an older server or no
    connection) nothing is refused here; the server checks the lane itself.

    Parameters
    ----------
    lane_id
        The operator's ``--video-lane``.
    rows
        :func:`fetch_video_lanes`.

    Returns
    -------
    str | None
        A plain refusal naming the lanes that can be used, or ``None``.
    """

    if rows is None:
        return None
    usable = [row for row in rows if row.get("servable") is True]
    names = (
        ", ".join(
            f"{row.get('lane_id')} ({row.get('label') or row.get('lane_id')})"
            for row in usable
        )
        or "none"
    )
    for row in rows:
        if row.get("lane_id") == lane_id:
            if row.get("servable") is True:
                return None
            note = str(row.get("note") or "").strip()
            return (
                f"video lane {lane_id!r} is not available on this server yet"
                + (f" ({note})" if note else "")
                + f". Lanes you can use: {names}."
            )
    return f"video lane {lane_id!r} is not one the server offers. Lanes you can use: {names}."


def resolve_video_lane(
    lane_id: str | None, session_id: str | None = None
) -> str | None:
    """Check ``--video-lane`` against the server's lane list before anything is made.

    ``None`` (no flag) is returned as is, without asking the server.

    Raises
    ------
    RuntimeError
        When the server lists lanes and this one is not servable.
    """

    if not lane_id:
        return None
    refusal = video_lane_refusal(lane_id, fetch_video_lanes(session_id))
    if refusal:
        raise RuntimeError(refusal)
    return lane_id


def _quality_ids(row: dict[str, Any]) -> list[str] | None:
    listed = row.get("qualities")
    if not isinstance(listed, list):
        return None
    return [
        str(q.get("id") if isinstance(q, dict) else q)
        for q in listed
        if (q.get("id") if isinstance(q, dict) else q)
    ]


def video_quality_refusal(
    quality: str, lane_id: str | None, rows: list[dict[str, Any]] | None
) -> str | None:
    """Why the server's lane list does not offer ``quality`` on the lane; ``None`` when it does.

    With no ``lane_id`` the lane the server marks ``default`` is meant. An older server (no list, or a
    list that names no qualities) cannot take a quality, so it is refused here in plain words.
    """

    if rows is None or not any(_quality_ids(row) is not None for row in rows):
        return "this server doesn't offer a video quality choice yet. Nothing was sent."
    row = next(
        (
            r
            for r in rows
            if (r.get("lane_id") == lane_id if lane_id else r.get("default") is True)
        ),
        None,
    )
    ids = _quality_ids(row) if row else None
    if not ids:
        which = f"video lane {lane_id!r}" if lane_id else "the server's default lane"
        return f"{which} has no video quality choice on this server. Nothing was sent."
    if quality in ids:
        return None
    return f"video quality {quality!r} is not offered on {lane_id or 'the default lane'}. Qualities you can use: {', '.join(ids)}."


def resolve_video_quality(
    quality: str | None, lane_id: str | None, session_id: str | None = None
) -> str | None:
    """Check ``--video-quality`` against the server's lane list before anything is made.

    ``None`` (no flag) is returned as is, without asking the server.

    Raises
    ------
    RuntimeError
        When the lane does not list that quality.
    """

    if not quality:
        return None
    refusal = video_quality_refusal(quality, lane_id, fetch_video_lanes(session_id))
    if refusal:
        raise RuntimeError(refusal)
    return quality


def check_cut_speed(cut: str | None, session_id: str | None = None) -> None:
    """Refuse ``--cut`` before anything is made when the server has no cut choice.

    A server that cannot be asked passes here; the draft asks again before it sends.

    Raises
    ------
    RuntimeError
        When the server answered without the choice.
    """

    if not cut:
        return
    base, token = load_drama_api_credentials(_repo_root())
    probe = DramaApiRunSession(
        base_url=base,
        token=token,
        out_dir=_repo_root(),
        session_id=session_id or env_session_id(),
    )
    try:
        offered = offers(probe, CUT_SPEED)
    finally:
        probe.client.close()
    if offered is False:
        raise RuntimeError(NO_CUT_CHOICE)


def save_spine_snapshot(desk: Path, episode: int, spine: dict[str, Any]) -> Path:
    """Save the spine as the desk's current story (``api/spine.json``) and the episode's (``epNN/api/spine.json``).

    Parameters
    ----------
    desk
        Series desk.
    episode
        Episode ordinal whose ``api/`` also gets a copy (local captions read it).
    spine
        ``GET /v1/spines/{id}`` JSON.

    Returns
    -------
    Path
        The series-level snapshot.
    """

    text = json.dumps(spine, ensure_ascii=False, indent=2) + "\n"
    for folder in (desk / "api", api_dir_for_episode(desk, episode)):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "spine.json").write_text(text, encoding="utf-8")
    for note in sync_desk_to_spine_takes(desk, spine):
        print(note)
    return desk / "api" / "spine.json"


def _filmed_seconds(facts: Mapping[str, Any] | None, ceiling: int) -> int:
    """Seconds a take filmed, from its take facts; the run's take length when unknown.

    Parameters
    ----------
    facts
        The take's facts from the server, if fetched.
    ceiling
        The run's take length (``clip_duration_seconds``).

    Returns
    -------
    int
        Whole seconds.
    """

    raw = facts.get("duration_seconds") if isinstance(facts, Mapping) else None
    return int(round(raw)) if isinstance(raw, (int, float)) and raw > 0 else ceiling


def sync_desk_to_spine_takes(desk: Path, spine: dict[str, Any]) -> list[str]:
    """Match the desk's take slots and take length to the story the server films.

    A 4:3 letterbox story films 10-second takes (fictora-drama #604; 7-second at 15 s, #617): three a
    30 s episode, six a 60 s one. The desk opens slots from its band, so the
    spine's ``beats_per_storyboard_set`` sets the slot count
    (:func:`creation.ops.state.sync_take_slots_to_spine`), and on a 4:3 story
    ``clip_duration_seconds`` follows the spine too, so estimates price the
    take the server films. Portrait desks are left exactly as they were.

    Parameters
    ----------
    desk
        Series desk.
    spine
        ``GET /v1/spines/{id}`` JSON.

    Returns
    -------
    list[str]
        Plain lines saying what changed; empty when nothing did.
    """

    if not series_path(desk).is_file():
        return []
    series = load_series(desk)
    notes = sync_take_slots_to_spine(series, spine)
    if notes:
        save_series(desk, series)
    seconds = spine_take_seconds(spine, series.band)
    if seconds is not None:
        cfg = load_production_config(desk)
        if cfg.clip_duration_seconds != seconds:
            notes.append(
                f"Letterbox story: takes film {seconds} s on the server; production config "
                f"clip_duration_seconds {cfg.clip_duration_seconds} → {seconds}."
            )
            save_production_config(desk, replace(cfg, clip_duration_seconds=seconds))
    return notes


def sync_spine_lines(
    desk: Path, spine: dict[str, Any], *, episode: int
) -> dict[str, int]:
    """Put the spine's performed lines on the desk take by take. Does not approve them.

    Parameters
    ----------
    desk
        Series desk.
    spine
        Spine JSON.
    episode
        Episode ordinal.

    Returns
    -------
    dict[str, int]
        Line count per take id.
    """

    series = load_series(desk)
    slot = episode_by_ordinal(series, episode)
    take_ids = [take.take_id for take in slot.takes]
    counts: dict[str, int] = {}
    for take_id, beats in zip(
        take_ids,
        beats_by_take(spine, episode=episode, take_count=len(take_ids)),
        strict=True,
    ):
        lines = [line for beat in beats for line in spoken_lines(spine, beat)]
        set_take_lines(desk, episode=episode, take_id=take_id, lines=lines)
        counts[take_id] = len(lines)
    return counts


def script_gate_text(desk: Path, spine: dict[str, Any], *, episode: int) -> str:
    """Return the script gate as text: each take's shots and lines.

    Parameters
    ----------
    desk
        Series desk.
    spine
        Spine JSON.
    episode
        Episode ordinal.

    Returns
    -------
    str
        Printable block.
    """

    slot = episode_by_ordinal(load_series(desk), episode)
    text = "\n".join(
        script_lines(
            spine, episode=episode, take_ids=[take.take_id for take in slot.takes]
        )
    )
    camera = locked_camera_line(spine, episode=episode)
    if camera:
        text += "\n" + camera
    notes = [
        *staging_contradiction_lines(spine, episode=episode),
        *hands_on_sound_lines(spine, episode=episode),
    ]
    if notes:
        text += "\n" + "\n".join(notes)
    # The hook line's words and options, read with the script (founder, 7 Oct 2026, L-20261005-11).
    text += "\n" + "\n".join(gate_hook_line_lines(desk, spine, episode))
    # The pitch card is the server's card of this script (decision A, 21 Oct 2026).
    text += (
        f"\nPitch card: the server's card of this script. Show it (`fictora-produce pitch --desk {desk} "
        f"--episode {episode}`) and, after the human's yes, `fictora-produce approve --desk {desk} --gate pitch "
        f"--episode {episode}`: the server draws no boards for this episode until then."
    )
    return text


def _resume_raw_clips(
    api_dir: Path,
    *,
    run: DramaApiRunSession,
    state: ProductionState,
    deadline: float,
    expected_clips: int | None = None,
) -> dict[str, Any] | None:
    """Pick up the take job this desk already paid for, or ``None`` to enrol a new one.

    Only the job enrolled with the desk's current retry suffix is resumed, so a
    ``retry-video --new-paid-take`` enrols its new take instead of reading the old one.
    """

    enrol_path = api_dir / "16_video_enrol.json"
    if not enrol_path.is_file():
        return None
    enrolled_with = (
        state.video_enrolled_suffix if state.video_enrolled_suffix is not None else ""
    )
    if enrolled_with != state.video_idempotency_suffix:
        return None
    try:
        enrol = json.loads(enrol_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    job_id = enrol.get("job_id") if isinstance(enrol, dict) else None
    if not isinstance(job_id, str) or not job_id.strip():
        return None
    raw_path = api_dir / STEP_RAW_CLIPS
    if raw_path.is_file():
        try:
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            raw = None
        # Only a record written once the job was complete counts (an older one could hold half a take).
        if (
            isinstance(raw, dict)
            and raw.get("coordinator_job_id") == job_id
            and raw.get("coordinator_status") == "completed"
            and raw.get("clips")
            and (expected_clips is None or len(raw["clips"]) >= expected_clips)
        ):
            return raw
    return wait_for_raw_scene_clips(
        run, job_id, deadline_seconds=deadline, expected_clips=expected_clips
    )


def _delivery_video_url(delivery: dict[str, Any]) -> str | None:
    for key in ("video_url", "url"):
        if delivery.get(key):
            return str(delivery[key])
    for row in delivery.get("deliveries") or []:
        if isinstance(row, dict):
            for key in ("video_url", "final_video_url", "url"):
                if row.get(key):
                    return str(row[key])
    episodes = delivery.get("episodes") or []
    if episodes and isinstance(episodes[0], dict):
        ep = episodes[0]
        for key in ("video_url", "final_video_url", "url"):
            if ep.get(key):
                return str(ep[key])
    return None


def _money(value: Any) -> float | None:
    """Parse a price the API sends as a decimal string (``"1.20"``) or a number."""

    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def table_estimate_usd(
    state: ProductionState, cfg: Any, *, cast_count: int, takes: int
) -> float:
    """Price ``takes`` takes from the dated table, on the endpoint the server films on.

    The server's last-named endpoint wins; with none, the lane pin's default
    (H3 Max Turbo for ``minimax-h3``). An endpoint with no verified price
    falls back to ``fallback_estimate_usd`` a take when the desk sets one, else
    to the Turbo rate for the take length.

    Parameters
    ----------
    state
        Desk production state (lane pin and the server's last-named endpoint).
    cfg
        Desk production config (take length, optional fallback).
    cast_count
        Drawn cast cards on the story (R2V reference-image ceiling); voice-only
        cast sends no plate, so it is not counted.
    takes
        Takes to price.

    Returns
    -------
    float
        Dollars for all ``takes``.
    """

    server = state.server_lane()
    lane = lane_endpoint(state.video_lane, server=server)
    references = reference_images_ceiling(cast_count, lane[0] if lane else "")
    seconds = cfg.clip_duration_seconds
    per_take = lane_take_usd(
        state.video_lane,
        seconds,
        on=fal_billing_day(),
        reference_images=references,
        server=server,
    )
    if per_take is None:
        fallback = getattr(cfg, "fallback_estimate_usd", None)
        per_take = (
            float(fallback)
            if fallback is not None
            else take_usd(
                H3_MAX_TURBO_I2V_ENDPOINT, H3_RESOLUTION, seconds, on=fal_billing_day()
            )
        )
    return round(float(per_take or 0.0) * takes, 2)


def lane_name(state: ProductionState) -> str:
    """Name the video model a desk's takes film on: the server's own name first, else the kit's table.

    Parameters
    ----------
    state
        Desk production state (lane pin, the server's last-named endpoint and label).

    Returns
    -------
    str
        A short name (``H3 Max Turbo``, or whatever the server calls a newer model).
    """

    return state.video_lane_label or lane_label(
        state.video_lane, server=state.server_lane()
    )


def lane_rate_words(state: ProductionState, *, on: date) -> str:
    """Name what a take films on and its per-second price (``H3 Max Turbo 768P at $0.02/s``).

    Parameters
    ----------
    state
        Desk production state (lane pin and the server's last-named endpoint).
    on
        Filming day (the Turbo promo ends 2026-09-30).

    Returns
    -------
    str
        Lane, resolution and dollars a second; says so when the lane has no verified rate.
    """

    server = state.server_lane()
    label = lane_name(state)
    endpoint = lane_endpoint(state.video_lane, server=server)
    if not known_lane(state.video_lane, server=server):
        # A model the kit's table does not know: the server prices it, the kit never guesses.
        return f"{label} (priced by the server)"
    if endpoint is None:
        return f"{label} (no verified $/s)"
    rate = video_usd_per_second(endpoint[0], endpoint[1], on=on)
    if rate is None:
        return f"{label} {endpoint[1]} (no verified $/s)"
    return f"{label} {endpoint[1]} at ${rate}/s"


def price_estimate(
    state: ProductionState,
    cfg: Any,
    estimate: dict[str, Any],
    *,
    cast_count: int,
    takes: int,
    on: date | None = None,
) -> tuple[float, str, list[str]]:
    """Price an estimate answer, naming the lane and $/s, and warn loudly when the server's dollars are missing or do not add up.

    The server's dated ``cost_estimate.total_usd`` is the estimate: it is
    priced on ``priced_on``, the day fal bills on (fictora-drama #534), and
    the kit names the rate for that same day. Kit #68 re-priced it on the
    desk's own calendar day and showed the higher number; fal's day turns
    over at 07:00Z (12:30 IST), so on the morning of a rate change in India
    that over-quoted a correct promo estimate and warned (L-20261001-7). Now
    a ``!!`` line appears only when the server's own numbers disagree with
    each other (rate x seconds against the video dollars, video + stills
    against the total), and then the higher of the total and the re-added
    sum is shown, so the human never says yes to the lower number. Without
    dollars (the server refused or skipped the estimate, or answered with no
    dollars) the kit's own price table is used on fal's billing day, and a
    ``!!`` line says so. A lane with no verified rate adds a second ``!!``
    line naming the rate that was used instead.

    Parameters
    ----------
    state
        Desk production state; call after ``remember_server_lane`` so the lane is current.
    cfg
        Desk production config (take length, optional fallback).
    estimate
        The ``batches/estimate`` answer (``estimate_skipped`` when the server refused it).
    cast_count
        Cast cards on the story (R2V reference-image ceiling).
    takes
        Takes being priced.
    on
        Billing day for the kit's own table (default: :func:`fal_billing_day` now).

    Returns
    -------
    tuple[float, str, list[str]]
        Dollars, a source phrase (always lane + $/s), and warning lines (empty
        when the server's dollars add up).
    """

    today = on or fal_billing_day()
    seconds = cfg.clip_duration_seconds
    cost = (
        estimate.get("cost_estimate")
        if isinstance(estimate.get("cost_estimate"), dict)
        else None
    )
    label = server_lane_label(estimate) or lane_name(state)
    if cost is not None and _money(cost.get("total_usd")) is not None:
        usd = _estimate_usd(estimate, fallback_usd=0.0)
        priced_on = _iso_day(cost.get("priced_on")) or today
        rate = lane_rate_words(state, on=priced_on)
        server_rate = _money(cost.get("usd_per_second"))
        take_line = server_take_line(estimate)
        if take_line:
            # Newer servers word the take price themselves (any model, no kit table).
            rate = f"{label}: {take_line}"
        elif server_rate is not None:
            rate = f"{label} {cost.get('video_resolution') or H3_RESOLUTION} at ${server_rate:g}/s"
        source = f"server estimate priced {cost.get('priced_on')} ({cost.get('takes')} take(s)); {rate}, {seconds} s a take"
        mismatch = _server_sum_mismatch(cost)
        if mismatch is None:
            return usd, source, []
        added, how = mismatch
        warning = (
            f"!! SERVER ESTIMATE DOES NOT ADD UP: the server says ${usd:.2f} total, but {how}, "
            f"which is ${added:.2f}. Showing the higher, ${max(usd, added):.2f}: check it before the human says yes."
        )
        return max(usd, added), source, [warning]
    table = table_estimate_usd(state, cfg, cast_count=cast_count, takes=takes)
    server = state.server_lane()
    fallback = getattr(cfg, "fallback_estimate_usd", None)
    desk_fallback = (
        f"the desk's fallback ${float(fallback):.2f} a take"
        if fallback is not None
        else None
    )
    if not known_lane(state.video_lane, server=server):
        # Only the server can price a lane this table does not know: no local-table alarm.
        stand_in = desk_fallback or "the default model's rate"
        note = (
            f"The server's price for {label} is unavailable right now; ${table:.2f} is a stand-in "
            f"({stand_in}), not a quote. Run the same command again for the server's price."
        )
        return table, f"no server price yet ({label}, {seconds} s a take)", [note]
    rate = lane_rate_words(state, on=today)
    if estimate.get("estimate_skipped"):
        why = (
            f"the server refused it: {str(estimate.get('detail') or 'no detail')[:160]}"
        )
    elif cost is not None:
        why = "the server named the lane but gave no dollars"
    else:
        why = "the server answer carried no dollars"
    warnings = [
        f"!! SERVER ESTIMATE FAILED ({why}). This number is the kit's LOCAL price table, not the server's: "
        "check it before the human says yes."
    ]
    if lane_take_usd(state.video_lane, seconds, on=today, server=server) is None:
        instead = desk_fallback or (
            f"the H3 Max Turbo rate (${video_usd_per_second(H3_MAX_TURBO_I2V_ENDPOINT, H3_RESOLUTION, on=today)}/s)"
        )
        warnings.append(
            f"!! {lane_label(state.video_lane, server=server)} has no verified price; priced at {instead}."
        )
    source = f"price table ({lane_label(state.video_lane, server=server)}, {seconds} s a take); {rate}"
    return table, source, warnings


def _iso_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _server_sum_mismatch(cost: dict[str, Any]) -> tuple[float, str] | None:
    """Check the server's estimate against its own parts; ``None`` when they add up.

    The server sends ``video_usd = usd_per_second x billed_seconds`` (plus
    reference images past the free ones on R2V), ``stills_usd = still_usd_each
    x (plates + boards)`` and ``total_usd = video_usd + stills_usd``. A part
    the answer leaves out is not checked.

    Returns
    -------
    tuple[float, str] | None
        The total re-added from its parts and a phrase saying which sum is off.
    """

    total = _money(cost.get("total_usd"))
    rate = _money(cost.get("usd_per_second"))
    seconds = _money(cost.get("billed_seconds"))
    video = _money(cost.get("video_usd"))
    stills = _money(cost.get("stills_usd"))
    each = _money(cost.get("still_usd_each"))
    if total is None:
        return None
    problems: list[str] = []
    if rate is not None and seconds is not None:
        by_rate = round(rate * seconds, 2)
        r2v = str(cost.get("video_endpoint_id") or "") == H3_MAX_R2V_ENDPOINT
        # R2V adds reference images on top of the seconds; nothing else does.
        if video is None:
            video = by_rate
        elif video < by_rate - 0.005 or (not r2v and abs(video - by_rate) >= 0.005):
            problems.append(f"{seconds:g} s at ${rate:g}/s is ${by_rate:.2f}")
            video = by_rate
    if each is not None:
        count = int(cost.get("plates") or 0) + int(cost.get("boards") or 0)
        by_count = round(each * count, 2)
        if stills is not None and abs(stills - by_count) >= 0.005:
            problems.append(f"{count} still(s) at ${each:.2f} is ${by_count:.2f}")
        stills = by_count
    if video is None or stills is None:
        return None
    added = round(video + stills, 2)
    if not problems and abs(added - total) < 0.005:
        return None
    problems.append(f"video ${video:.2f} + stills ${stills:.2f}")
    return added, "; ".join(problems)


def _estimate_usd(payload: dict[str, Any], *, fallback_usd: float) -> float:
    """Return the estimate's dollars: the server's dated ``cost_estimate.total_usd`` first.

    Older answers carried a top-level total; neither -> ``fallback_usd``.
    """

    cost = payload.get("cost_estimate")
    if isinstance(cost, dict):
        total = _money(cost.get("total_usd"))
        if total is not None:
            return total
    for key in ("total_usd", "estimated_usd", "usd", "total_cost_usd"):
        value = _money(payload.get(key))
        if value is not None:
            return value
    return float(fallback_usd)


def bind_desk(
    desk: Path,
    *,
    prompt: str,
    preset_id: str,
    video_lane: str | None = None,
    episode_ordinal: int = 1,
    preset: tuple[str, str] | None = None,
    video_quality: str | None = None,
) -> ProductionState:
    """Attach API orchestration to an existing series desk.

    Parameters
    ----------
    desk
        Series desk.
    prompt
        The premise.
    preset_id
        Operator's ``--preset-id``; checked against the published catalog.
    video_lane
        Video lane pinned on the draft; ``None`` sends none (the server picks the story's lane).
    video_quality
        Video quality pinned on the same draft; ``None`` sends none.
    episode_ordinal
        Episode the binding is for.
    preset
        ``(preset_id, version)`` already resolved by :func:`resolve_preset`; skips a second catalog read.

    Returns
    -------
    ProductionState
        The saved binding. A desk still at ``new`` whose brief changed prints one
        line to stderr: the next ``step`` drafts the new brief.
    """

    desk = desk.expanduser().resolve()
    series = load_series(desk)
    pid, version = preset or resolve_preset(preset_id)
    before = load_production(desk) if production_path(desk).is_file() else None
    api_dir = api_dir_for_episode(desk, episode_ordinal)
    api_dir.mkdir(parents=True, exist_ok=True)
    state = ensure_production(
        desk,
        prompt=plan_prompt(prompt),
        preset_id=pid,
        preset_version=version,
        video_lane=video_lane,
        video_quality=video_quality,
        episode_ordinal=episode_ordinal,
        band=series.band,
    )
    save_run_meta(
        api_dir, session_id=state.session_id, preset_id=pid, preset_version=version
    )
    save_production(desk, state)
    if (
        before is not None
        and state.phase == "new"
        and _without_kit_directive(before.prompt.strip())
        != _without_kit_directive(state.prompt.strip())
    ):
        # A re-brief after a pause: say plainly that the next step sends these words (L-20261002).
        print(
            f"The brief changed: the next `fictora-produce step --desk {desk}` drafts the new brief "
            "(a new draft; the earlier one is not reused).",
            file=sys.stderr,
        )
    return state


def unbound_desk_recovery(
    desk: Path, *, prompt_arg: str, preset_id: str, just_made: bool = False
) -> str:
    """Say how to carry on when ``start`` finds its dated desk already on disk (L-20260930-13).

    Parameters
    ----------
    desk
        The desk ``start`` would have made.
    prompt_arg
        The operator's ``--prompt`` exactly as typed (``@file`` stays ``@file``).
    preset_id
        The preset ``start`` was asked for.
    just_made
        True when this very ``start`` made the desk and then failed to bind it.

    Returns
    -------
    str
        The exact ``bind`` command for a desk an earlier ``start`` left unbound, or the
        ``step`` command for a desk that is already bound.
    """

    if production_path(desk).is_file():
        state = load_production(desk)
        return (
            f"series desk already exists and is already bound (session {state.session_id}, "
            f"phase {state.phase}): {desk}\n"
            f"Carry on with: uv run fictora-produce step --desk {shlex.quote(str(desk))}\n"
            "Or give the series another name to start a new desk."
        )
    prompt = (
        shlex.quote(prompt_arg)
        if len(prompt_arg) <= 120
        else "@<the same premise file>"
    )
    command = (
        f"uv run fictora-produce bind --desk {shlex.quote(str(desk))} --prompt {prompt} "
        f"--preset-id {shlex.quote(preset_id)}"
    )
    why = (
        "the desk was made but not bound"
        if just_made
        else "series desk already exists but was never bound (an earlier start stopped "
        "before binding, e.g. on a wrong preset id)"
    )
    return (
        f"{why}: {desk}\n"
        f"Finish it with: {command}\n"
        "(add any production flags you gave start, such as --language or --delivery-format)\n"
        "Or delete that folder and run start again."
    )


def _open_run(desk: Path, state: ProductionState) -> DramaApiRunSession:
    base, token = load_drama_api_credentials(_repo_root())
    api_dir = api_dir_for_episode(desk, state.episode_ordinal)
    api_dir.mkdir(parents=True, exist_ok=True)
    return DramaApiRunSession(
        base_url=base,
        token=token,
        out_dir=api_dir,
        session_id=state.session_id,
    )


def follow_story_lane(state: ProductionState, spine: Any, *, out: Any = None) -> bool:
    """Follow the lane the server reports for the story; say so when the server moved a show the desk already had.

    Display, prices and labels only: calls on an existing story never send the lane.

    Returns
    -------
    bool
        ``True`` when the desk's saved lane changed (the caller saves the state).
    """

    previous = state.video_lane
    if not state.remember_story_lane(spine):
        return False
    if previous:
        print(
            f"The server moved this show to {lane_label(state.video_lane)}; the desk now follows it.",
            file=out or sys.stdout,
        )
    return True


def status_message(desk: Path) -> str:
    """Return a one-line operator status for the desk, led by a line when the server moved its lane."""

    state = load_production(desk)
    moved = ""
    if state.spine_id:
        run = None
        try:
            run = _open_run(desk, state)
            buffer = io.StringIO()
            if follow_story_lane(state, run.spine(state.spine_id), out=buffer):
                save_production(desk, state)
                moved = buffer.getvalue()
        except Exception as exc:
            print(f"(could not read the server's video lane: {exc})", file=sys.stderr)
        if run is not None:
            print_story_glance(run, state.spine_id, state.episode_ordinal)
            run.client.close()
    return moved + (
        f"episode={state.episode_ordinal} phase={state.phase} spine={state.spine_id or '—'} "
        f"session={state.session_id}"
    )


def _first_episode_of_series(desk: Path, episode: int) -> bool:
    return episode == 1 and not load_series(desk).continuing


def envelope_line(desk: Path, *, episode: int, next_usd: float) -> str:
    """Say where the episode's spend stands against its envelope. A warning, never a stop.

    Parameters
    ----------
    desk
        Series desk.
    episode
        Episode ordinal.
    next_usd
        Money the next step would add.

    Returns
    -------
    str
        ``$X of $Y envelope`` with a ``!!`` warning past the envelope or past 2x.
    """

    series = load_series(desk)
    slot = episode_by_ordinal(series, episode)
    envelope = envelope_usd(
        first_episode=_first_episode_of_series(desk, episode), band=series.band
    )
    projected = slot.spend_usd + next_usd
    line = f"${projected:.2f} of a ${envelope:.2f} envelope for ep{episode:02d}"
    if projected > envelope * 2:
        return f"!! {line}: past 2x. Warn the human and escalate before filming (warn only; nothing is blocked)."
    if projected > envelope:
        return f"!! {line}: over the envelope (warn only; say it to the human)."
    return line


def download_boards(
    desk: Path,
    state: ProductionState,
    spine: dict[str, Any],
    *,
    episode: int,
    sets: list[int] | None = None,
) -> list[tuple[int, Path]]:
    """Download an episode's current boards (or only ``sets``) as ``board-epNN-tK-vN.png`` and remember them.

    Parameters
    ----------
    desk
        Series desk.
    state
        Production state; its board paths, frame digests and board inputs are updated (the caller saves it).
    spine
        Spine JSON after the drawing.
    episode
        Episode ordinal.
    sets
        Only these boards (a redraw); default every current board.

    Returns
    -------
    list[tuple[int, Path]]
        ``(set index, file)`` per board.
    """

    ep_dir = _episode_dir(desk, episode)
    (ep_dir / "boards").mkdir(parents=True, exist_ok=True)
    found = board_assets(spine, episode=episode)
    if sets is not None:
        found = [(index, url) for index, url in found if index in sets]
    if not found and sets is None:
        found = list(
            enumerate(
                board_urls_for_episode(
                    spine, api_dir_for_episode(desk, episode), ordinal=episode
                ),
                1,
            )
        )
    made: list[tuple[int, Path]] = []
    fetch = httpx.Client(timeout=120.0)
    try:
        for index, url in found:
            made.append(
                (
                    index,
                    download_to_versioned(
                        fetch, url, ep_dir / "boards", f"board-ep{episode:02d}-t{index}"
                    ),
                )
            )
    finally:
        fetch.close()
    drawn = frames_by_set(spine, episode=episode)
    take_count = len(episode_by_ordinal(load_series(desk), episode).takes)
    for index, path in made:
        key = f"ep{episode:02d}-t{index}"
        state.board_paths[f"t{index}"] = (
            str(path.relative_to(desk)) if path.is_relative_to(desk) else str(path)
        )
        state.board_digests[key] = frames_digest(drawn.get(index, []))
        state.board_inputs[key] = board_inputs(
            spine, episode=episode, set_index=index, take_count=take_count
        )
        if key in state.boards_stale:
            state.boards_stale.remove(key)
    return made


def drawn_board_sets(spine: dict[str, Any], *, episode: int) -> set[int]:
    """Takes of an episode whose live board the server drew (it names the job that drew it).

    Parameters
    ----------
    spine
        Spine JSON.
    episode
        Episode ordinal.

    Returns
    -------
    set[int]
        Set indices with a current, server-drawn board.
    """

    wanted = episode_id_for(spine, episode)
    found: set[int] = set()
    for asset in spine.get("media_assets") or []:
        if (
            not isinstance(asset, dict)
            or asset.get("relation_type") != "episode"
            or asset.get("relation_id") != wanted
            or asset.get("stale")
            or not asset.get("url")
            or not asset.get("source_job_id")
        ):
            continue
        match = re.search(r"_set(\d+)$", str(asset.get("asset_id") or ""))
        if match:
            found.add(int(match.group(1)))
    return found


def board_report(
    desk: Path,
    run: DramaApiRunSession,
    state: ProductionState,
    spine: dict[str, Any],
    *,
    episode: int,
    made: list[tuple[int, Path]],
    redraw: bool,
    clip_seconds: int,
    drawn_earlier: bool = False,
) -> list[str]:
    """Book the boards, record each take's estimate, and say brightness, shot list and the take price.

    Brightness is information only: a dark board is the human's call.

    Parameters
    ----------
    desk
        Series desk.
    run
        Session (reads the exposure).
    state
        Production state (lane, spine).
    spine
        Spine JSON.
    episode
        Episode ordinal.
    made
        ``(set index, file)`` from :func:`download_boards`.
    redraw
        True for a redraw.
    clip_seconds
        Take length the estimate is priced at.
    drawn_earlier
        The boards were already drawn on the server (an earlier run): they are
        picked up, and nothing is booked.

    Returns
    -------
    list[str]
        Printable lines: brightness, shot list, safe zones, cost, the take price.
    """

    series = load_series(desk)
    slot = episode_by_ordinal(series, episode)
    desk_takes = {take.take_id for take in slot.takes}
    brightness: dict[int, float] = {}
    exposure: dict[str, Any] | None = None
    try:
        exposure = measure_board_exposure(
            run, spine_id=state.spine_id or "", episode=episode
        )
        brightness = {
            int(board.get("set_index") or 1): float(board["mean_percent"])
            for board in exposure.get("boards") or []
            if isinstance(board, dict) and board.get("mean_percent") is not None
        }
    except SystemExit as exc:
        run.emit("board_exposure_unavailable", detail=str(exc)[:300])
    priced = _server_episode_price(run, state, episode)
    if priced is not None:
        state.remember_server_lane(priced.lane, label=priced.label)
    cast_count = len(drawn_cast_rows(spine))
    lane = lane_endpoint(state.video_lane, server=state.server_lane())
    references = reference_images_ceiling(cast_count, lane[0] if lane else "")
    take_price = (
        priced.take_usd
        if priced is not None
        else lane_take_usd(
            state.video_lane,
            clip_seconds,
            on=fal_billing_day(),
            reference_images=references,
            server=state.server_lane(),
        )
    )
    lines: list[str] = []
    for index, path in made:
        take_id = f"t{index}"
        on_desk = take_id in desk_takes
        if not drawn_earlier:
            record_spend(
                desk,
                episode=episode,
                usd=float(STILL_USD),
                take_id=take_id if on_desk else None,
                unit="board",
            )
        if on_desk and take_price is not None:
            record_estimate(desk, episode=episode, take_id=take_id, usd=take_price)
        luma, source = (
            (brightness[index], "server")
            if index in brightness
            else (
                measure_board_luma(path).mean_percent,
                "measured here",
            )
        )
        lines.append(
            f"{take_id} board {path.name}: brightness {luma:.1f}% ({source}). Information only."
        )
    lines += shot_list_lines(spine, episode=episode, sets=[index for index, _ in made])
    # One shot putting the same person at both edges (fictora-drama board_edge_risks; warnings only).
    lines += edge_duplicate_risk_lines(
        exposure, desk=str(desk), episode=episode, sets=[index for index, _ in made]
    )
    # An unnamed extra drawn with a named character's traits (fictora-drama extras_apart_from_cast).
    lines += extra_lookalike_lines(
        exposure, desk=str(desk), episode=episode, sets=[index for index, _ in made]
    )
    # The server's picture check of each board (warnings only; fictora-drama picture_checks).
    lines += board_picture_check_lines(
        spine, episode=episode, sets=[index for index, _ in made]
    )
    cost = 0.0 if drawn_earlier else float(STILL_USD) * len(made)
    what = "Picked up" if drawn_earlier else ("Redrew" if redraw else "Drew")
    lines.append(
        f"{what} {len(made)} board(s): ${cost:.2f} booked"
        + (
            " (already drawn on the server; nothing new drawn)."
            if drawn_earlier
            else "."
        )
    )
    if priced is not None:
        lines.append(f"Filming episode {episode} on the server's price: {priced.line}.")
    elif take_price is None:
        label = lane_name(state)
        lines.append(
            f"{label}: the server prices the take at the estimate step."
            if not known_lane(state.video_lane, server=state.server_lane())
            else f"{label} has no verified price in the table; the take is not estimated."
        )
    else:
        what_goes = (
            f"up to {references} reference images"
            if lane and lane[0] == H3_MAX_R2V_ENDPOINT
            else "it opens on this board; cast plates are not sent"
        )
        rate = lane_rate_words(state, on=fal_billing_day())
        lines.append(
            f"A take will cost about ${take_price:.2f} on {rate} ({clip_seconds} s, {what_goes})."
        )
    return lines


@dataclass(frozen=True)
class _ServerEpisodePrice:
    line: str
    take_usd: float
    lane: tuple[str, str] | None
    label: str | None


def _server_episode_price(
    run: DramaApiRunSession, state: ProductionState, episode: int
) -> _ServerEpisodePrice | None:
    try:
        estimate = stages.estimate_batch(
            run, spine_id=state.spine_id or "", episode=episode
        )
    except (SystemExit, httpx.HTTPError) as exc:
        run.emit("board_take_price_unavailable", detail=str(exc)[:300])
        return None
    line = server_take_line(estimate)
    cost = estimate.get("cost_estimate")
    if estimate.get("estimate_skipped") or line is None or not isinstance(cost, dict):
        return None
    video_usd, takes = cost.get("video_usd"), cost.get("takes")
    if video_usd is None or not isinstance(takes, int) or takes < 1:
        return None
    return _ServerEpisodePrice(
        line=line,
        take_usd=float(video_usd) / takes,
        lane=server_lane(estimate),
        label=server_lane_label(estimate),
    )


def step_retry_unit(episode: int, phase: str) -> str:
    """Return the ``attempts`` unit that counts ``retry-step`` runs of one stage of one episode.

    Parameters
    ----------
    episode
        Episode ordinal.
    phase
        The stage's ready phase (``ready_boards_enrol`` ...).

    Returns
    -------
    str
        ``step-retry-epNN-<phase>``.
    """

    return f"step-retry-ep{episode:02d}-{phase}"


def step_retry_prefix(state: ProductionState) -> str | None:
    """Return the idempotency prefix for the current stage after a ``retry-step``, else ``None``.

    Built from the desk's stable prefix and the retry count, so a retried stage
    never reuses the failed job's key, and an interrupted retry run again picks
    up its own job instead of paying twice.

    Parameters
    ----------
    state
        Production state.

    Returns
    -------
    str | None
        ``<desk prefix>-step-retry-epNN-<phase>-rN`` or ``None`` when the stage was never retried.
    """

    unit = step_retry_unit(state.episode_ordinal, state.phase)
    count = state.attempts.get(unit, 0)
    if not count:
        return None
    return f"{state.idempotency_prefix}-{unit}-r{count}"


def draft_unit(episode: int) -> str:
    """Return the ``pending`` unit that holds an accepted draft while its plan job runs.

    Parameters
    ----------
    episode
        Episode ordinal.

    Returns
    -------
    str
        ``draft-epNN``.
    """

    return f"draft-ep{episode:02d}"


def draft_key_prefix(state: ProductionState) -> str:
    """Return the idempotency prefix the draft is sent under: fixed by the desk, new per retry.

    A re-run of ``step`` after a dead session sends the same key, so the server
    answers with the draft it already accepted instead of authoring (and
    charging) a second one (L-20260926-4). ``retry-step`` bumps the stage's
    retry count, which gives a deliberate re-draft a new key
    (:func:`step_retry_prefix`). ``start_draft`` adds the brief's hash
    (``-b<hash>``), so an edited brief is a new key too (L-20261002).

    Parameters
    ----------
    state
        Production state (its ``idempotency_prefix`` is stable for the desk).

    Returns
    -------
    str
        ``<desk prefix>-epNN`` or, after ``retry-step``, ``<desk prefix>-step-retry-epNN-new-rN``.
    """

    return step_retry_prefix(state) or (
        f"{state.idempotency_prefix}-ep{state.episode_ordinal:02d}"
    )


def plates_key_salt(
    desk: Path,
    state: ProductionState,
    spine: Mapping[str, Any],
    *,
    intended: set[str],
) -> str:
    """The plates step's enrol key ending: empty on a first run, else a hash of what is owed now.

    The enrol key was fixed per desk and episode, so a desk moved back to the
    plates step (a hand rewind, an object redraw asked by hand) sent the key of
    the job that already finished: the server handed that job back, nothing
    was drawn and the kit said "Cast drawn" (L-20261014-1). Now, when the
    pictures the story owes (characters with no current plate, objects with no
    current picture) are not exactly what this step means to draw, or a plates
    job of this episode already finished under this kit, the key ends on a
    short hash of the owed ids. A first run keeps the key it always had. The
    ending is saved before the send and reused until the job is done, so a
    re-run while it is in flight picks up the same job and never pays twice.

    Parameters
    ----------
    desk
        Series desk.
    state
        Production state (the ending is saved on it).
    spine
        The story just before the send.
    intended
        Cast and prop ids this step means to draw.

    Returns
    -------
    str
        ``""`` or ``-o<8 hex>``.
    """

    slot = f"ep{state.episode_ordinal:02d}"
    if slot in state.plates_key_salts:
        return state.plates_key_salts[slot]
    cast, props = (
        cast_owing_plates(spine),
        objects_to_draw(spine, episode=state.episode_ordinal),
    )
    owed = {cast_id for cast_id, _ in cast} | {prop_id for prop_id, _ in props}
    attempt = state.attempts.get(f"plates-{slot}", 0)
    salt = (
        ""
        if owed == intended and not attempt
        else f"-o{owed_digest(owed, attempt=attempt)}"
    )
    state.plates_key_salts[slot] = salt
    save_production(desk, state)
    return salt


def plates_job_done(desk: Path, state: ProductionState) -> None:
    """The plates job finished: drop its saved key ending and count it, so the next run never replays it."""

    slot = f"ep{state.episode_ordinal:02d}"
    state.plates_key_salts.pop(slot, None)
    state.attempts[f"plates-{slot}"] = state.attempts.get(f"plates-{slot}", 0) + 1
    save_production(desk, state)


def save_new_object_pictures(
    desk: Path, spine: Mapping[str, Any], *, episode: int
) -> list[Path]:
    """Save each current object picture the desk has no copy of yet next to this episode's plates, to look at.

    Parameters
    ----------
    desk
        Series desk.
    spine
        Spine JSON after the step that may have drawn objects.
    episode
        The episode whose ``plates/`` folder receives them.

    Returns
    -------
    list[Path]
        The files saved. A picture that could not be saved is noted and skipped; it stays on the server.
    """

    new = [
        (stem, url)
        for stem, url in object_picture_urls(spine)
        if not any(
            desk.glob(f"ep[0-9][0-9]/plates/{glob.escape(stem)}-ep[0-9][0-9]-v*")
        )
    ]
    plates = _episode_dir(desk, episode) / "plates"
    refresh_changed_pictures(desk, spine)
    saved: list[Path] = []
    if not new:
        return saved
    with httpx.Client(timeout=120.0) as fetch:
        for stem, url in new:
            try:
                plates.mkdir(parents=True, exist_ok=True)
                path = download_to_versioned(
                    fetch, url, plates, f"{stem}-ep{episode:02d}"
                )
                record_source(desk, path, url)
                saved.append(path)
            except (httpx.HTTPError, OSError) as exc:
                _note(
                    _episode_dir(desk, episode),
                    f"!! {stem} picture not saved on the desk ({exc}); it is on the server, "
                    "and the next cast or storyboard step saves it",
                )
    return saved


def plates_price(
    run: Any, spine_id: str, *, cast_count: int, kit_objects: int, legacy: bool = False
) -> tuple[float, str, float, int | None]:
    """The plates step's price: the cast at the still price, the objects at the server's price.

    The server's picture job draws the objects it suggested as well as the kept ones, so its
    count (``story-objects/missing``) is the one priced; the kit never prices an object itself.
    The objects are never priced below the kit's own count (the kept objects it sees owed), which
    keeps the number safe-high while a server does not count suggestions or does not answer.

    Parameters
    ----------
    run
        Session.
    spine_id
        The story.
    cast_count
        Character pictures this step draws.
    kit_objects
        Kept objects the kit sees owed a picture.
    legacy
        A desk from before 6 Oct 2026 never shows a price, so the server is not read.

    Returns
    -------
    tuple[float, str, float, int | None]
        Dollars, what they cover for the price line, the object part of the dollars, and the
        server's count of object pictures owed (``None`` for an older server, or when the kit's own
        count set the price).

    Raises
    ------
    ObjectPriceUnreadable
        The server's answer could not be read (not an older server); nothing is priced.
    """

    kit_usd = round(float(STILL_USD) * kit_objects, 2)
    server = None if legacy else server_objects_owed(run, spine_id)
    objects, objects_usd, note = kit_objects, kit_usd, ""
    priced_by_server = False
    if server is None:
        if kit_objects:
            note = " (the server gave no object price, an older server: counted from the story's own object list)"
    elif round(server[1], 2) >= kit_usd:
        objects, objects_usd = server[0], round(server[1], 2)
        priced_by_server = True
    else:
        note = f" (the server counted {server[0]}, fewer than the story's {kit_objects}: the higher price is shown)"
    what = f"{cast_count} character picture(s)"
    if objects or note:
        what += f" + {objects} object picture(s) owed across the story{note}"
    return (
        round(float(STILL_USD) * cast_count + objects_usd, 2),
        what,
        objects_usd,
        server[0] if server is not None and priced_by_server else None,
    )


def book_legacy_plates(
    desk: Path, ep: int, plates: int, objects: int, job_id: str | None = None
) -> None:
    """Book a legacy desk's plates step as it always was: every picture at the still price."""

    if plates or objects:
        record_spend(
            desk,
            episode=ep,
            usd=round(float(STILL_USD) * (plates + objects), 2),
            unit=f"plates x{plates}"
            + (f" + object pictures x{objects}" if objects else ""),
            job_id=job_id,
        )


def drawing_spend_stop(
    desk: Path,
    state: ProductionState,
    *,
    kind: str,
    confirm_spend: bool,
    count: int | None,
    usd: float | None = None,
    what: str | None = None,
) -> StepResult | None:
    """Price a plate or board drawing; draw only on ``--confirm-spend`` after that price was shown.

    Plates and boards were paid by a bare ``step``, so a chained command drew
    plates before the producer's yes (The Gallery Heiress, L-20261006-17, $0.90).
    The first ``step`` shows the price and sends nothing; the confirm needs
    that price on the desk. (Filming no longer works this way: since 3 Nov 2026
    ``--confirm-spend`` films in one call and the server reports any overage.) Desks created before 6 Oct 2026 keep
    drawing on a bare ``step`` (rules epoch).

    Parameters
    ----------
    desk
        Series desk.
    state
        Production state (saved when the price is shown).
    kind
        ``plates`` or ``boards``.
    confirm_spend
        The operator's ``--confirm-spend``.
    count
        Takes to draw boards for; ``None`` when ``usd`` prices the plates.
    usd
        The price when it is not ``count`` stills (the plates step's server-priced objects).
    what
        What the price covers, when it is not the plain count.

    Returns
    -------
    StepResult | None
        The price, with nothing sent; ``None`` to draw now.

    Raises
    ------
    RuntimeError
        ``--confirm-spend`` before any price was shown, or the price now is higher than the one
        shown (nothing sent).
    """

    if is_legacy(desk):
        return None
    key = f"{kind}-ep{state.episode_ordinal:02d}"
    if usd is None:
        assert count is not None
        now = round(float(STILL_USD) * count, 2)
    else:
        now = round(usd, 2)
    if confirm_spend:
        if key in state.drawing_estimates:
            shown = state.drawing_estimates[key]
            if usd is not None and now > shown + 0.001:
                raise RuntimeError(
                    f"Stopped, nothing drawn: the {kind} price is now ${now:.2f}, not the ${shown:.2f} that "
                    f"was shown. Run `fictora-produce step --desk {desk}` without --confirm-spend, show "
                    "the human the new number, then confirm."
                )
            return None
        raise RuntimeError(
            f"Stopped, nothing drawn: no price shown for the {kind} yet. Run `fictora-produce step "
            f"--desk {desk}` without --confirm-spend, show the human the number, then confirm."
        )
    usd = now
    state.drawing_estimates[key] = usd
    save_production(desk, state)
    what = what or (
        f"{count} character picture(s)"
        if kind == "plates"
        else f"{count} storyboard(s), one a take; then the server draws a picture of each new "
        f"story object the episode brings, if any (${float(STILL_USD):.2f} each)"
    )
    return StepResult(
        state.phase,
        f"{kind.capitalize()} for episode {state.episode_ordinal}: {what}, about ${usd:.2f}. "
        "Nothing drawn yet.\n"
        f"Human yes, then `fictora-produce step --desk {desk} --confirm-spend`.",
        (),
    )


def run_step(
    desk: Path,
    *,
    confirm_spend: bool = False,
    accept_notices: Sequence[str] = (),
    narrator_heard_only: Sequence[str] = (),
    narrator_on_screen: Sequence[str] = (),
    ask: Callable[[str], str] | None = None,
    single_frame_start: bool = False,
    no_single_frame_start: bool = False,
    keep_preset_look: bool = False,
    _spend_yes: bool = False,
) -> StepResult:
    """Run the next automated API step for the current phase.

    The server holds a board drawing (and filming) while the episode's pitch
    card has no yes (the kit sends ``pitch-card-1``); an old desk yes on the
    episode in progress is carried to the server first
    (:func:`creation.pitch_card.carry_before_paid_step`).

    Before a paid plate or board drawing it refuses, with nothing sent, when the
    desk drew a look frame the look yes does not cover (:func:`look_gate_refusal`).
    It also stops before one while a character named like a narrator has no
    saved answer to "heard only, never seen?" (:mod:`creation.narrator_cast`):
    ``ask`` asks it, or the ``narrator_*`` names answer it; with neither the
    step stops and names both flags. Right after the draft it asks when it can,
    and otherwise says the next step will.

    The draft pauses, with nothing sent, on a brief that asks for a photoreal look
    or names a real person until the operator passes ``accept_notices``
    (:mod:`creation.stylised_only`).

    Parameters
    ----------
    desk
        Series desk.
    confirm_spend
        The human's explicit yes to spend. At the estimate (or the spend
        gate) it films in this one call: the server quotes the film and
        reports any overage (no earlier ``step`` that prints the estimate is
        needed, founder 3 Nov 2026). Plates and boards still need their
        price shown first (:func:`drawing_spend_stop`).
    accept_notices
        Brief notice kinds the creator acknowledged (``style_not_available``,
        ``real_person_not_allowed``); read by the draft step only.
    narrator_heard_only, narrator_on_screen
        Names the operator answered "heard only" / "on screen" for.
    ask
        Prompt function for the narrator question, or ``None`` when nobody
        can answer.
    single_frame_start
        ``--single-frame-start`` (tests only: the single-picture opening is off
        by default since 9 Oct 2026, fictora-drama #694): sends
        ``single_frame_start: true``.
    no_single_frame_start
        ``--no-single-frame-start``: this film opens each take on the
        storyboard (``single_frame_start: false``). Either choice is taken with
        the spend yes (or on a desk waiting to film whose film was not sent
        yet) and kept per film key (:func:`_take_single_frame_start`), so a
        resumed ``step`` sends the same body.
    keep_preset_look
        Episode 1's plates on a new show: the human says the preset's look is
        the one: the server drops any drawn options and lifts its hold
        (``DELETE .../look-options``), and ``step`` does not stop for the art
        style pick (``look-options``, GRAFT 15 Oct 2026).
    _spend_yes
        Internal: this call follows the spend yes in the same run.

    Returns
    -------
    StepResult
        Phase, message and files.
    """

    desk = desk.expanduser().resolve()
    state = load_production(desk)
    if state.phase in PAID_DRAWING_PHASES:
        # The server holds paid drawing until the episode's card has its yes; an
        # old desk yes on the episode in progress is carried there once.
        carry_before_paid_step(desk, state.episode_ordinal)
        refusal = look_gate_refusal(desk)
        if refusal:
            raise RuntimeError(refusal)
    cfg = load_production_config(desk)
    run = _open_run(desk, state)
    if state.phase == "ready_cast_enrol" and keep_preset_look and state.spine_id:
        # The human keeps the preset's look: the server drops any drawn options and lifts its hold.
        from creation.look_options_commands import keep_preset_look as _keep_preset

        try:
            _keep_preset(desk, run, state.spine_id)
        except RuntimeError:
            run.client.close()
            raise
    if state.phase == "ready_cast_enrol" and not keep_preset_look and state.spine_id:
        # Art style before plates (GRAFT, 15 Oct 2026): the server says whether this story is
        # offered a pick; a continuing show, a pinned or picked look, or drawn plates never is.
        from creation.look_options_commands import look_options_refusal

        offer = look_options_refusal(desk, run, state.spine_id)
        if offer:
            run.client.close()
            raise RuntimeError(offer)
    retry_prefix = step_retry_prefix(state)
    run.prefix = retry_prefix or paid_key_prefix(desk, state, run.prefix, scope="step")
    ep = state.episode_ordinal
    ep_dir = _episode_dir(desk, ep)
    paths: list[str] = []

    rerun = f"fictora-produce step --desk {desk}"
    try:
        choice = stages.single_frame_start_choice(
            single_frame_start, no_single_frame_start
        )
    except ValueError:
        run.client.close()
        raise RuntimeError(
            "--single-frame-start and --no-single-frame-start cannot go together; nothing was sent."
        ) from None
    if choice is not None and not (
        (state.phase in {"ready_estimate", "wait_spend"} and confirm_spend)
        or state.phase == "ready_video"
    ):
        run.client.close()
        raise RuntimeError(
            f"{stages.single_frame_start_flag(choice)} goes with `step --confirm-spend` at the spend yes "
            f"(this desk is at {state.phase}); nothing was sent."
        )
    if choice is not None and state.phase == "ready_video":
        # Recorded under the key `_film` sends (its prefix follows the phase).
        try:
            _take_single_frame_start(
                desk, state, run, spend_yes=_spend_yes, choice=choice
            )
        except RuntimeError:
            run.client.close()
            raise
    try:
        if state.spine_id and (
            state.phase in PAID_DRAWING_PHASES
            or narrator_heard_only
            or narrator_on_screen
        ):
            # Before any plate or board is drawn: a narrator-named character
            # is heard only or drawn as the operator said, never as guessed.
            settle_narrators(
                desk, run, run.spine(state.spine_id), heard_only=narrator_heard_only,
                on_screen=narrator_on_screen, ask=ask, rerun=rerun, out=sys.stderr,
            )  # fmt: skip
        if state.phase == "new":
            # The premise goes as the creator wrote it (decision D6, 21 Oct 2026): the server
            # writes the cast to its own floor and rules; a directive an older run stored is taken off.
            effective_prompt = plan_prompt(state.prompt)
            if effective_prompt != state.prompt:
                state.prompt = effective_prompt
            narration = narrator_warning(effective_prompt, desk=desk)
            if narration:
                print(narration, file=sys.stderr)
                _note(ep_dir, narration.splitlines()[0].lstrip("! "))
            # Saved before anything is sent, so a desk that never stored its
            # prefix keeps this one and a re-run sends the same draft key.
            save_production(desk, state)
            unit = draft_unit(ep)

            def keep_accepted(record: dict[str, Any]) -> None:
                state.pending[unit] = record
                save_production(desk, state)

            try:
                spine_id, plan = stages.start_draft(
                    run,
                    prompt=effective_prompt,
                    preset_id=state.preset_id,
                    preset_version=state.preset_version,
                    band=state.band,
                    video_lane=state.video_lane,
                    video_quality=state.video_quality,
                    spoken_language=cfg.spoken_language,
                    locale=cfg.locale,
                    delivery_format=cfg.delivery_format,
                    cut_speed=cfg.cut_speed,
                    opening_action=cfg.opening_action,
                    harness_flags=cfg.harness_flags,
                    deadline_seconds=cfg.poll_plan_deadline_seconds,
                    accept_notices=accept_notices,
                    desk=str(desk),
                    key_prefix=draft_key_prefix(state),
                    resume=state.pending.get(unit),
                    on_accepted=keep_accepted,
                )
            except BriefNoticePause as exc:
                _note(ep_dir, str(exc))
                # Not a failure: the desk stays at `new` until the creator chooses.
                raise RuntimeError(str(exc)) from exc
            except SystemExit as exc:
                # fictora-drama #962: the server's fitted version and choice (details.fit_proposals),
                # printed word for word; an older server's refusal text still pauses the old way.
                proposals = line_fit.proposals_from_exit(exc)
                pause = (
                    line_fit.pause_text(proposals, desk=desk)
                    if proposals
                    else locked_lines_pause(str(exc.code), desk=desk)
                )
                if pause is None:
                    raise
                _note(ep_dir, pause)
                # Not a failure: the desk stays at `new` so the edited brief drafts next (under
                # its own key). The record stays, marked, so the same brief re-run shows this
                # pause again from its plan job instead of paying for a second draft.
                record = state.pending.get(unit)
                if record is not None:
                    record["paused"] = (
                        line_fit.LINE_NEEDS_CREATOR_CHOICE
                        if proposals
                        else locked_lines_pause_code(str(exc.code))
                    )
                    save_production(desk, state)
                raise RuntimeError(pause) from exc
            state.spine_id = spine_id
            state.phase = "ready_cast_enrol"
            state.last_error = None
            state.pending.pop(unit, None)
            save_run_meta(
                api_dir_for_episode(desk, ep),
                session_id=state.session_id,
                spine_id=spine_id,
                preset_id=state.preset_id,
                preset_version=state.preset_version,
            )
            save_production(desk, state)
            spine = run.spine(spine_id)
            if follow_story_lane(state, spine):
                save_production(desk, state)
            save_spine_snapshot(desk, ep, spine)
            counts = sync_spine_lines(desk, spine, episode=ep)
            _note(
                ep_dir,
                f"Draft complete (episode 1 alone). spine_id={spine_id} plan={plan.get('status')}",
            )
            gate = script_gate_text(desk, spine, episode=ep)
            try:
                settle_narrators(
                    desk, run, spine, heard_only=narrator_heard_only, on_screen=narrator_on_screen,
                    ask=ask, rerun=rerun, out=sys.stderr,
                )  # fmt: skip
            except NarratorQuestionOpen as question:
                # The draft is done; the plates wait for the answer.
                gate += "\n" + str(question).replace(
                    "Stopped, nothing drawn: ", "Before the plates: ", 1
                )
            versus = "\n".join(brief_vs_spine_lines(state.prompt, spine, episode=ep))
            if versus:
                _note(ep_dir, versus)
                gate += "\n" + versus
            # Nudges only (fictora-drama #538): the job's own list, else the spine's for this episode.
            notes = "\n".join(
                warning_lines(
                    for_episode(
                        authoring_warnings(plan) or authoring_warnings(spine),
                        episode_id_for(spine, ep),
                        spine,
                    ),
                    spine,
                    desk=desk,
                )
            )
            if notes:
                _note(ep_dir, notes)
                gate += "\n" + notes
            names = named_cast_stop(spine, episode=ep, desk=str(desk), heads_up=True)
            if names:
                _note(ep_dir, names)
                gate += "\n" + names
            for notice in [
                *description_notices(spine.get("cast") or []),
                *left_out_lines(spine, episode_id_for(spine, ep)),
            ]:
                _note(ep_dir, notice)
                gate += "\n" + notice
            # Free warnings before any picture is paid for (Three Payments Late).
            sided = one_sided_side_lines(spine)
            touches = touch_owner_heads_up(spine, episode=ep, desk=str(desk))
            for warning in [*sided, *([touches] if touches else [])]:
                _note(ep_dir, warning)
                gate += "\n" + warning
            return StepResult(
                state.phase,
                f"Draft done. spine_id={spine_id}. {sum(counts.values())} lines on the desk.\n{gate}\n"
                "Next: run step again for cast plates (the script gate comes after the plates).",
                (),
            )

        if state.phase == "ready_cast_enrol":
            if not state.spine_id:
                raise RuntimeError("spine_id missing")
            # From episode 2 this gate is for the characters the episode
            # brought in: only their pictures are new (the approved ones are
            # reused), and the enrol carries the episode's own tag.
            spine_now = run.spine(state.spine_id)
            # A young creature's proportions, sparkle on adults and an adult's face at their stated age
            # are the server's own swaps now (fictora-drama #969, decisions C12; cast_drawing_anchors).
            for line in one_sided_side_lines(spine_now):
                _note(ep_dir, line)
            owing: set[str] | None = None
            if ep >= 2:
                owing = {
                    cast_id
                    for cast_id, _ in cast_owing_pictures(
                        spine_now, episode=ep, whole_story=True
                    )
                }
            # Story objects owed a picture (fictora-drama story_props) are drawn by the
            # same step, one still each, never per take.
            objects_owed = objects_to_draw(spine_now, episode=ep)
            legacy = is_legacy(desk)
            if not legacy:
                voices_first = voices_first_refusal(
                    desk, spine_now, episode=ep, run=run, stage="the plates"
                )
                if voices_first:
                    raise RuntimeError(voices_first)
            cast_count = (
                len(owing) if owing is not None else len(drawn_cast_rows(spine_now))
            )
            plates_usd, plates_what, objects_usd, owed_before = plates_price(
                run,
                state.spine_id,
                cast_count=cast_count,
                kit_objects=len(objects_owed),
                legacy=legacy,
            )
            priced = drawing_spend_stop(
                desk,
                state,
                kind="plates",
                confirm_spend=confirm_spend,
                count=None,
                usd=plates_usd,
                what=plates_what,
            )
            if priced is not None:
                return priced
            salt = plates_key_salt(
                desk,
                state,
                spine_now,
                intended={
                    *(
                        owing
                        if owing is not None
                        else (str(row["cast_id"]) for row in drawn_cast_rows(spine_now))
                    ),
                    *(prop_id for prop_id, _ in objects_owed),
                },
            )
            enrolment = stages.enrol_cast(
                run,
                spine_id=state.spine_id,
                prompt=state.prompt,
                preset_id=state.preset_id,
                preset_version=state.preset_version,
                tag=f"ep{ep}" if ep >= 2 else "ep1",
                key_salt=salt,
            )
            plates_job_done(desk, state)
            spine = run.spine(state.spine_id)
            api_dir = api_dir_for_episode(desk, ep)
            (ep_dir / "plates").mkdir(parents=True, exist_ok=True)
            object_paths: list[str] = []
            fetch = httpx.Client(timeout=120.0)
            try:
                for index, (cast_id, url) in enumerate(
                    cast_plate_pairs(spine, api_dir, only=owing), start=1
                ):
                    path = download_to_versioned(
                        fetch, url, ep_dir / "plates", f"plate-ep{ep:02d}-{index}"
                    )
                    record_source(desk, path, url, owner=cast_id)
                    paths.append(str(path))
                # Each story object's picture waiting for the yes, beside the plates.
                for stem, url in object_picture_urls(
                    spine,
                    only={
                        prop_id
                        for prop_id, _ in objects_owing_approval(spine, episode=ep)
                    },
                ):
                    path = download_to_versioned(
                        fetch, url, ep_dir / "plates", f"{stem}-ep{ep:02d}"
                    )
                    record_source(desk, path, url)
                    object_paths.append(str(path))
            finally:
                fetch.close()
            # Paid: the cast plates, and the object pictures at the price re-read at confirm,
            # pro rata to the pictures the job drew. A legacy desk keeps its old flat booking.
            cast_plates = len(paths)
            enrol_job = enrolment.job_id or None
            object_booking, object_unit = 0.0, "object pictures (server price)"
            drawn_objects = len(objects_owed) - len(objects_to_draw(spine, episode=ep))
            if enrol_job and take_job_booked(desk, enrol_job):
                _note(
                    ep_dir,
                    f"The plates job {enrol_job} is already booked; not booked again.",
                )
            elif legacy:
                book_legacy_plates(desk, ep, len(paths), drawn_objects, enrol_job)
            else:
                if objects_usd > 0:
                    try:
                        owed_after = server_objects_owed(run, state.spine_id)
                        verified = True
                    except ObjectPriceUnreadable:
                        owed_after, verified = None, False
                    server_drop = (
                        owed_before - owed_after[0]
                        if owed_before is not None and owed_after is not None
                        else 0
                    )
                    if server_drop > 0:
                        before, drawn = owed_before or 0, server_drop
                    else:
                        before, drawn = len(objects_owed), drawn_objects
                    if verified and drawn > 0 and before > 0:
                        drawn = min(drawn, before)
                        object_booking = round(objects_usd * drawn / before, 2)
                        object_unit = f"object pictures x{drawn} of {before} (server price, pro rata)"
                    elif not verified:
                        object_booking = objects_usd
                        _note(
                            ep_dir,
                            "Object pictures booked at the confirmed price, unverified: the server's count "
                            "could not be re-read after the job.",
                        )
                    else:
                        _note(
                            ep_dir,
                            "No object picture was drawn by this job (the owed count did not drop; "
                            "it may have risen during the job): no object line was booked.",
                        )
                if cast_plates:
                    record_spend(
                        desk,
                        episode=ep,
                        usd=round(float(STILL_USD) * cast_plates, 2),
                        unit=f"plates x{cast_plates}",
                        job_id=enrol_job,
                    )
                if object_booking:
                    record_spend(
                        desk,
                        episode=ep,
                        usd=object_booking,
                        unit=object_unit,
                        job_id=enrol_job,
                    )
            object_paths.extend(
                str(path) for path in save_new_object_pictures(desk, spine, episode=ep)
            )
            paths.extend(object_paths)
            # Every character this step owed must have come back with a
            # picture; otherwise say so, not "Cast drawn" (L-20261008-17).
            missing = cast_without_pictures(
                spine,
                owing
                if owing is not None
                else [str(row["cast_id"]) for row in drawn_cast_rows(spine)],
            )
            if missing:
                stop = cast_stop_message(
                    missing, enrolment.terminal, spine=spine, desk=str(desk)
                )
                _note(ep_dir, stop)
                return StepResult(state.phase, stop, ())
            state.phase = "wait_plates"
            state.drawing_estimates.pop(f"plates-ep{ep:02d}", None)
            save_production(desk, state)
            _note(
                ep_dir,
                f"Cast enrol complete: {cast_plates} plate(s), ${float(STILL_USD) * cast_plates + object_booking:.2f}"
                + (f" (objects ${object_booking:.2f})" if object_booking else "")
                + ". Open plates/ and approve.",
            )
            # The server's picture check of each plate drawn (warnings only).
            checked = plate_picture_check_lines(spine, only=owing)
            for line in checked:
                if line.startswith("!!"):
                    _note(ep_dir, line)
            return StepResult(
                state.phase,
                "Cast drawn. Human gate: review plates/, then `fictora-produce approve --gate plates`."
                + ("\n" + "\n".join(checked) if checked else ""),
                tuple(paths),
            )

        if state.phase == "ready_estimate" and confirm_spend:
            # One call films (founder, 3 Nov 2026): no earlier estimate step is needed.
            # The server quotes the film when it admits it and reports any overage.
            state.phase = "wait_spend"
        if state.phase in {"wait_plates", "wait_script", "wait_board", "wait_spend"}:
            gate = {
                "wait_plates": "plates",
                "wait_script": "script",
                "wait_board": "board",
                "wait_spend": "spend",
            }[state.phase]
            if state.phase == "wait_spend" and confirm_spend:
                # Filming is paid too: the server holds it while the card needs a yes.
                carry_before_paid_step(desk, ep)
                # The voices gate: nothing films until every speaking voice has the human's yes.
                refused = voices_film_refusal(
                    desk, run.spine(state.spine_id or ""), episode=ep, run=run
                )
                if refused:
                    raise RuntimeError(refused)
                state.phase = "ready_video"
                save_production(desk, state)
                return run_step(
                    desk,
                    confirm_spend=False,
                    single_frame_start=single_frame_start,
                    no_single_frame_start=no_single_frame_start,
                    _spend_yes=True,
                )
            # One step at a time (founder phone test, 22 Oct 2026): the voices
            # come after the script's yes, never beside the script.
            return StepResult(
                state.phase,
                f"Waiting on human gate `{gate}` (episode {ep}). Use fictora-produce approve.",
                (),
            )

        if state.phase == "ready_boards_enrol":
            print_story_glance(run, state.spine_id, ep)
            spine_now = run.spine(state.spine_id or "")
            take_count = len(episode_by_ordinal(load_series(desk), ep).takes)
            if take_count and drawn_board_sets(spine_now, episode=ep) >= set(
                range(1, take_count + 1)
            ):
                # Every take's board is already drawn on the server (an earlier run): pick them
                # up. No price, no draw, nothing booked (Low Tide ep 2, 16 Oct 2026).
                save_spine_snapshot(desk, ep, spine_now)
                state.board_paths = {}
                made = download_boards(desk, state, spine_now, episode=ep)
                paths.extend(str(path) for _, path in made)
                report = board_report(
                    desk,
                    run,
                    state,
                    spine_now,
                    episode=ep,
                    made=made,
                    redraw=False,
                    clip_seconds=cfg.clip_duration_seconds,
                    drawn_earlier=True,
                )
                state.exposure_accept_dim = False
                state.phase = "wait_board"
                state.drawing_estimates.pop(f"boards-ep{ep:02d}", None)
                save_production(desk, state)
                _note(
                    ep_dir,
                    "Boards picked up (already drawn): "
                    + "; ".join(report[: len(made)]),
                )
                return StepResult(
                    state.phase,
                    "\n".join(report)
                    + "\nNext: look at the board and the shot list; check its rows follow the shot plan. "
                    "Say yes (`fictora-produce approve --gate board`) or redraw one (`redraw-board --take tN --note 'what is wrong'`).",
                    tuple(paths),
                )
            # The server says who the boards would refuse for a picture
            # (cast_pictures_owed): offer it now, never learn it from the 422.
            held = boards_held_for_pictures(desk, state, spine_now, episode=ep)
            if held is not None:
                return held
            # Name check and hook-mouth check, before paying for the boards.
            stop = named_cast_stop(spine_now, episode=ep, desk=str(desk))
            if stop:
                _note(ep_dir, stop)
                raise RuntimeError(stop)
            mouth = hook_mouth_stop(spine_now, episode=ep)
            if mouth:
                raise RuntimeError(
                    "Stopped before the boards. " + mouth + " Nothing was sent."
                )
            conflicts = staging_contradiction_lines(spine_now, episode=ep)
            if conflicts:
                raise RuntimeError(
                    "Stopped before the boards. Nothing was sent.\n"
                    + "\n".join(conflicts)
                )
            if not is_legacy(desk):
                voices_first = voices_first_refusal(
                    desk, spine_now, episode=ep, run=run, stage="the boards"
                )
                if voices_first:
                    raise RuntimeError(voices_first)
            priced = drawing_spend_stop(
                desk,
                state,
                kind="boards",
                count=len(episode_by_ordinal(load_series(desk), ep).takes),
                confirm_spend=confirm_spend,
            )
            if priced is not None:
                return priced
            resumed: list[str] = []
            finished: list[dict[str, Any]] = []
            stages.enrol_boards(
                run,
                spine_id=state.spine_id or "",
                prompt=state.prompt,
                preset_id=state.preset_id,
                preset_version=state.preset_version,
                tag=f"ep{ep}",
                episode=ep,
                deadline_seconds=cfg.poll_boards_deadline_seconds,
                on_resume=resumed.append,
                on_terminal=finished.append,
            )
            spine = run.spine(state.spine_id or "")
            save_spine_snapshot(desk, ep, spine)
            state.board_paths = {}
            made = download_boards(desk, state, spine, episode=ep)
            if not made:
                raise RuntimeError(
                    f"the boards job completed but the spine has no board for {episode_id_for(spine, ep)}"
                )
            paths.extend(str(path) for _, path in made)
            paths.extend(
                str(path) for path in save_new_object_pictures(desk, spine, episode=ep)
            )
            report = board_report(
                desk,
                run,
                state,
                spine,
                episode=ep,
                made=made,
                redraw=False,
                clip_seconds=cfg.clip_duration_seconds,
                # The server already had them (409 boards_already_generated): nothing was drawn or charged.
                drawn_earlier=bool(resumed),
            )
            report += staging_notice_lines(finished[0] if finished else None)
            state.exposure_accept_dim = False
            state.phase = "wait_board"
            state.drawing_estimates.pop(f"boards-ep{ep:02d}", None)
            save_production(desk, state)
            _note(ep_dir, "Boards drawn: " + "; ".join(report[: len(made)]))
            return StepResult(
                state.phase,
                "\n".join(report)
                + "\nNext: look at the board and the shot list; check its rows follow the shot plan. "
                "Say yes (`fictora-produce approve --gate board`) or redraw one (`redraw-board --take tN --note 'what is wrong'`).",
                tuple(paths),
            )

        if state.phase == "ready_estimate":
            estimate = stages.estimate_batch(
                run, spine_id=state.spine_id or "", episode=ep
            )
            spine = run.spine(state.spine_id or "")
            follow_story_lane(state, spine)
            state.remember_server_lane(
                server_lane(estimate), label=server_lane_label(estimate)
            )
            stopped = film_stop_message(spine, episode=ep)
            if stopped:
                return StepResult(state.phase, stopped, ())
            slot = episode_by_ordinal(load_series(desk), ep)
            cast_count = len(drawn_cast_rows(spine))
            state.estimate_usd, source, warnings = price_estimate(
                state, cfg, estimate, cast_count=cast_count, takes=len(slot.takes)
            )
            warnings = [
                *stranded_preflight(spine, unit=f"ep{ep:02d}", desk=desk, episode=ep),
                *warnings,
            ]
            voices_line = next_take_voices_line(desk, run, spine)
            unvoiced = voices_pending_for_film(desk, spine, episode=ep, run=run)
            if unvoiced:
                who = ", ".join(v.name for v in unvoiced)
                warnings.append(
                    f"!! VOICES NOT APPROVED: {who}. Filming is refused until the human keeps or picks "
                    f"each voice (`fictora-produce voice --desk {desk} --list`)."
                )
            state.phase = "wait_spend"
            save_production(desk, state)
            budget = envelope_line(desk, episode=ep, next_usd=state.estimate_usd)
            _note(
                ep_dir,
                " ".join(
                    [
                        *warnings,
                        f"Estimate ${state.estimate_usd:.2f} before take ({source}). {budget}",
                    ]
                ),
            )
            scope = f"episode {ep} alone, {len(slot.takes)} take(s)" + (
                f"; episodes 1-{ep - 1} are not filmed or booked again"
                if ep > 1
                else ""
            )
            return StepResult(
                state.phase,
                "".join(f"{line}\n" for line in warnings)
                + f"{voices_line}\n"
                + f"Estimate ${state.estimate_usd:.2f} for {scope} ({source}).\n{budget}\n"
                "Human yes, then `fictora-produce step --confirm-spend`.",
                (),
            )

        if state.phase == "ready_video":
            print_story_glance(run, state.spine_id, ep)
            return _film(
                desk,
                run,
                state,
                cfg=cfg,
                paths=paths,
                spend_confirmed=confirm_spend or _spend_yes,
            )

        if state.phase == "complete":
            return StepResult(
                state.phase,
                f"Episode {ep} already complete. video={state.last_delivery_url}. Next episode: "
                f'fictora-produce author --desk {desk} --episode {ep + 1} --line "…"',
                (),
            )

        if state.phase == "failed":
            if CAST_NOT_APPROVED in (state.last_error or ""):
                raise RuntimeError(
                    f"Episode {ep} stopped at `{state.failed_phase or 'an unrecorded stage'}`: {state.last_error}\n"
                    f"Nothing more was sent. {reapprove_plates_hint(desk)}"
                )
            raise RuntimeError(
                f"Episode {ep} stopped at `{state.failed_phase or 'an unrecorded stage'}`: {state.last_error}\n"
                'Nothing more was sent. After fixing the cause: `fictora-produce retry-step --desk D --cause "..."`, '
                "then `fictora-produce step`."
            )
        raise RuntimeError(f"unknown phase: {state.phase}")
    except SystemExit as exc:
        if isinstance(exc, ConnectionDropped):
            # The job is still on the server. Marking the desk failed left only
            # paid restarts (L-20261006-14); left where it was, the next `step`
            # picks the job up under the same key. Every desk (founder, 7 Oct 2026).
            # A server that stayed busy (502/503/504, ServerBusy) is the same case
            # (L-20261005-21).
            raise
        if state.phase != "failed":
            state.failed_phase = state.phase
        state.phase = "failed"
        state.last_error = str(exc)
        save_production(desk, state)
        if CAST_NOT_APPROVED in str(exc.code):
            raise SystemExit(f"{exc.code}\n{reapprove_plates_hint(desk)}") from exc
        plain = explain_film_refusal(str(exc.code))
        if plain is not None:
            raise SystemExit(f"{exc.code}\n{plain}") from exc
        raise
    finally:
        run.client.close()


@dataclass
class CollectedTakes:
    """What :func:`collect_takes` put on the desk."""

    jobs: list[str]
    booked_usd: float
    paths: list[str]
    first_url: str | None
    #: Clips the job returned for another episode (an older server filmed more than asked).
    foreign: list[str]
    #: Who is on screen per shot, from each take's facts (``shots[].people``); empty on an older server.
    on_screen: list[str] = field(default_factory=list)
    #: Clips of this episode the kit could not tie to a take (no take number and no request that names
    #: one): not downloaded, not booked, no facts saved; never filed under a guessed take.
    unplaced: list[str] = field(default_factory=list)
    #: The desk takes the clips were filed under, once each, in order (a Wan take is several shot clips).
    takes: list[str] = field(default_factory=list)


def take_for_clip(
    clip: dict[str, Any],
    position: int,
    *,
    desk_takes: list[str],
    asked: list[str],
    clips: list[dict[str, Any]],
    foreign: bool,
) -> tuple[str | None, str]:
    """The desk take a filmed clip belongs to, by explicit identity only, or ``None`` and why.

    1. The clip's take number from the server (``set_index``, from ``relation.id`` ``..._setNN``;
       a Wan shot's ``..._setNN_beatNN`` names its take, so a take's shots all file under it).
    2. Without one: the film request, when it asked for exactly one take and one clip came back.
    3. Without one: a whole-episode film whose job returned exactly the episode's takes and
       nothing else, none numbered: the server numbers takes by their place in the job's
       ``depends_on`` (``take_index``), so the place is the server's own identity.

    Anything else is not guessed: a clip with no take number on a film that asked for
    some of the takes would otherwise land on t1 by position (#66 review), and its
    facts and sound effects with it.

    Parameters
    ----------
    clip
        One clip from :func:`creation.harness.raw_video.wait_for_raw_scene_clips`.
    position
        Its 1-based place among this episode's clips.
    desk_takes
        The episode's takes on the desk.
    asked
        The takes the film request asked for.
    clips
        Every clip of this episode the job returned.
    foreign
        Whether the job also returned another episode's clips.

    Returns
    -------
    tuple[str | None, str]
        ``(take_id, "")`` or ``(None, reason)``.
    """

    index = clip.get("set_index")
    if isinstance(index, int):
        take_id = f"t{index}"
        if take_id in desk_takes:
            return take_id, ""
        return (
            None,
            f"the server numbers it take {index}, which is not a take on the desk ({', '.join(desk_takes)})",
        )
    if len(asked) == 1 and len(clips) == 1:
        return asked[0], ""
    numbered = any(isinstance(c.get("set_index"), int) for c in clips)
    if (
        asked == desk_takes
        and len(clips) == len(desk_takes)
        and not numbered
        and not foreign
    ):
        return desk_takes[position - 1], ""
    return None, (
        f"it has no take number (set_index) and this film asked for {', '.join(asked) or 'no take'} "
        f"with {len(clips)} clip(s) back; not filed under a guessed take"
    )


def seed_attempt_for(
    desk: Path, *, episode: int, take_ids: list[str] | None = None
) -> int | None:
    """Return the next compile attempt for a re-film (the most films of the takes in scope, plus one).

    ``None`` when none of them was filmed yet: a first film sends no ``seed_attempt`` (the server's 1).

    Parameters
    ----------
    desk
        Series desk.
    episode
        Episode ordinal.
    take_ids
        Takes in scope; default every take of the episode.

    Returns
    -------
    int | None
        ``previous + 1`` or ``None``.
    """

    slot = episode_by_ordinal(load_series(desk), episode)
    films = [
        take.filmed_count
        for take in slot.takes
        if take_ids is None or take.take_id in take_ids
    ]
    most = max(films, default=0)
    return most + 1 if most else None


def collect_takes(
    desk: Path,
    run: DramaApiRunSession,
    state: ProductionState,
    raw: dict[str, Any],
    *,
    episode: int,
    clip_seconds: int,
    spine: dict[str, Any],
    asked: list[str] | None = None,
    book: bool = True,
) -> CollectedTakes:
    """Download one episode's filmed takes raw into ``takes/``, save their take facts, book spend, mark them filmed.

    Every take of the episode the job filmed is collected and booked (it was paid for),
    so a one-take re-film collects the one take the server filmed. The raw take is the
    file the human watches before Use it or Change this; ``finish`` still downloads the
    server's finished episode.

    Parameters
    ----------
    desk
        Series desk.
    run
        Session (reads take facts).
    state
        Production state (lane, spine).
    raw
        :func:`creation.harness.raw_video.wait_for_raw_scene_clips` result.
    episode
        Episode filmed.
    clip_seconds
        Take length, for pricing a take without facts.
    spine
        Spine JSON (the episode's id).
    asked
        The takes the film request asked for (default: every take of the episode).
        A clip is filed under a take only by explicit identity (:func:`take_for_clip`).
    book
        ``False`` only downloads the takes (``collect-takes`` on a film the desk already
        booked): no take facts, spend or film count.

    Returns
    -------
    CollectedTakes
        Job lines, dollars booked, files, the first clip URL, clips of other episodes, and
        clips that could not be tied to a take.
    """

    ep_dir = _episode_dir(desk, episode)
    episode_id = episode_id_for(spine, episode)
    foreign = [
        f"{clip.get('episode_id')} ({clip.get('job_id')})"
        for clip in raw.get("clips") or []
        if clip.get("episode_id") not in ("", episode_id)
    ]
    clips = episode_clips(raw, episode_id=episode_id)
    slot = episode_by_ordinal(load_series(desk), episode)
    take_ids = [take.take_id for take in slot.takes]
    (ep_dir / "takes").mkdir(parents=True, exist_ok=True)
    today = fal_billing_day()
    booked = 0.0
    jobs: list[str] = []
    paths: list[str] = []
    on_screen: list[str] = []
    unplaced: list[str] = []
    filed: list[str] = []
    cast_names = cast_names_from(spine)
    shots_of = Counter(
        clip["set_index"] for clip in clips if isinstance(clip.get("set_index"), int)
    )
    for position, clip in enumerate(clips, start=1):
        take_id, why = take_for_clip(
            clip, position, desk_takes=take_ids, asked=list(asked or take_ids), clips=clips,
            foreign=bool(foreign),
        )  # fmt: skip
        if take_id is None:
            run.emit(
                "take_without_desk_slot",
                job_id=clip.get("job_id"),
                index=clip.get("set_index"),
                reason=why,
            )
            unplaced.append(
                f"take job `{clip.get('job_id')}` ({clip.get('url')}): {why}"
            )
            continue
        shot = filed.count(take_id) + 1 if shots_of[clip.get("set_index")] > 1 else None
        first_of_take = take_id not in filed
        filed.append(take_id)
        with httpx.Client(timeout=300.0) as fetch:
            path = download_to_versioned(
                fetch,
                str(clip["url"]),
                ep_dir / "takes",
                f"take-ep{episode:02d}-{take_id}"
                + (f"-shot{shot}" if shot else "")
                + "-raw",
                default_suffix=".mp4",
            )
        paths.append(str(path))
        if not book:
            continue
        if clip.get("job_id") and take_job_booked(desk, str(clip["job_id"])):
            # A run cut off mid-collect already booked and counted this take.
            jobs.append(
                f"{take_id}: take job `{clip['job_id']}` (already booked; not booked again)"
            )
            continue
        facts = fetch_take_facts(run, str(clip["job_id"]), spine_id=state.spine_id)
        # A Wan shot prints the server's "Take 1 · shot 2 of 3" beside its desk take.
        head = take_head(take_id, facts)
        priced: tuple[float, str] | None = None
        if facts is not None:
            save_take_facts(
                desk, episode=episode, take_id=take_id, facts=facts, spine=spine
            )
            priced = take_facts_usd(facts, on=today)
            on_screen += on_screen_lines(head, facts, cast_names)
            on_screen += take_soundtrack_lines(head, facts)
            # The server's picture check of the take's stills (warnings only).
            on_screen += take_picture_check_lines(facts, take_id=head)
            state.remember_server_lane(
                server_lane(facts), label=server_lane_label(facts)
            )  # the caller saves the state
        if priced is None:
            estimate = lane_take_usd(
                state.video_lane, clip_seconds, on=today, server=state.server_lane()
            )
            priced = (
                (estimate, "estimate from the price table")
                if estimate is not None
                else None
            )
        if priced is not None:
            record_spend(
                desk,
                episode=episode,
                usd=priced[0],
                take_id=take_id,
                # The seconds the take filmed (the server sizes each take), not the run's ceiling.
                unit=f"{'shot' if shot else 'take'} {_filmed_seconds(facts, clip_seconds)}s",
                job_id=str(clip.get("job_id") or "") or None,
            )
            booked += priced[0]
        if first_of_take:
            # One film of the take, however many shot clips it came back as.
            record_filmed(desk, episode=episode, take_id=take_id)
        jobs.append(
            f"{head}: take job `{clip['job_id']}`"
            # Which vendor filmed it: the facts' endpoint_id is the frozen lane id.
            + take_vendor_note(facts)
            + (
                f" ({priced[1]}, ${priced[0]:.2f})"
                if priced
                else " (not priced; book by hand)"
            )
        )
    return CollectedTakes(
        jobs,
        booked,
        paths,
        str(clips[0]["url"]) if clips else None,
        foreign,
        on_screen,
        unplaced,
        list(dict.fromkeys(filed)),
    )


def on_screen_lines(
    take_id: str, facts: dict[str, Any] | None, cast_names: dict[str, str]
) -> list[str]:
    """``tK on screen, per shot:`` then one line per shot with a head count; empty when the server sent none.

    Parameters
    ----------
    take_id
        ``t1`` ...
    facts
        The take facts (or ``None``).
    cast_names
        ``cast_id`` to display name.

    Returns
    -------
    list[str]
        Printable lines (indented under the header).
    """

    shots = shot_people_lines(facts, cast_names)
    if not shots:
        return []
    return [f"{take_id} on screen, per shot (take facts):"] + [
        f"  {line}" for line in shots
    ]


def take_soundtrack_lines(take_id: str, facts: dict[str, Any] | None) -> list[str]:
    """``tK Soundtrack: …`` when the server said whose voices the take's sound is; empty from an older server.

    Parameters
    ----------
    take_id
        ``t1`` ...
    facts
        The take facts (or ``None``).

    Returns
    -------
    list[str]
        One printable line, or none.
    """

    from creation.post.soundtrack import soundtrack_from

    soundtrack = soundtrack_from(facts)
    if not soundtrack.sent:
        return []
    return [f"{take_id} {soundtrack.one_line()}"]


def unplaced_warning(unplaced: list[str]) -> str:
    """Say loudly which clips were not filed under any take (and why), so a human places them."""

    if not unplaced:
        return ""
    return (
        "\n!! Not filed under any take (not downloaded, no facts saved, not booked, not marked filmed): "
        + "; ".join(unplaced)
        + ". It was paid for: book it by hand, and tell engineering with the take job id. Never file it "
        "under a take by hand without knowing which take it is."
    )


def foreign_warning(foreign: list[str]) -> str:
    """Say loudly that the job filmed another episode too (never booked here)."""

    if not foreign:
        return ""
    return (
        "\n!! The server also filmed another episode: "
        + ", ".join(foreign)
        + ". They were not downloaded or booked "
        "here. Tell engineering with the video job id (the deploy may not film one episode alone)."
    )


def _take_single_frame_start(
    desk: Path,
    state: ProductionState,
    run: DramaApiRunSession,
    *,
    spend_yes: bool = False,
    choice: bool = True,
) -> None:
    """Record the operator's opening choice on the film key ``step`` is about to send (saved).

    ``choice`` ``True`` is ``--single-frame-start`` (kept in
    ``single_frame_start_keys``), ``False`` is ``--no-single-frame-start``
    (kept in ``single_frame_start_off_keys``). A key already recorded with the
    same choice keeps it; one recorded with the other choice is refused. Right
    after the spend yes the film is new, so the key is recorded. On a desk
    already waiting to film, a film this step may have sent without the choice
    (its request is on the desk under the same retry suffix) is never sent
    again with a different body under its key.

    Raises
    ------
    RuntimeError
        The film may already have gone out with another opening.
    """

    ep = state.episode_ordinal
    key = stages.video_enrol_key(run.prefix, ep, state.video_idempotency_suffix)
    flag = stages.single_frame_start_flag(choice)
    keys = (
        state.single_frame_start_keys if choice else state.single_frame_start_off_keys
    )
    others = (
        state.single_frame_start_off_keys if choice else state.single_frame_start_keys
    )
    if key in keys:
        return
    if key in others:
        raise RuntimeError(
            f"Episode {ep}'s film was already sent with {stages.single_frame_start_flag(not choice)}, so "
            "`step` carries on the same way (a film key never goes out with a different body). "
            "Run `step` without the flag to finish it."
        )
    sent = api_dir_for_episode(desk, ep) / "16_video_request.json"
    if (
        not spend_yes
        and state.video_enrolled_suffix == state.video_idempotency_suffix
        and sent.is_file()
    ):
        raise RuntimeError(
            f"Episode {ep}'s film was already sent once without {flag}, so `step` carries on "
            "the same way (a film key never goes out with a different body). The opening choice is taken at "
            f"the spend yes: `step --confirm-spend {flag}`."
        )
    keys.append(key)
    save_production(desk, state)


def _film(
    desk: Path,
    run: DramaApiRunSession,
    state: ProductionState,
    *,
    cfg: Any,
    paths: list[str],
    spend_confirmed: bool,
) -> StepResult:
    """Film the current episode alone (or pick up its job), collect every take raw with its take facts, book spend."""

    ep = state.episode_ordinal
    api_dir = api_dir_for_episode(desk, ep)
    expected = len(episode_by_ordinal(load_series(desk), ep).takes) or None
    raw = _resume_raw_clips(
        api_dir,
        run=run,
        state=state,
        deadline=cfg.poll_video_deadline_seconds,
        expected_clips=expected,
    )
    delivery: dict[str, Any] | None = None
    if raw is None:
        music_question = music_feeling_film_lines(desk, run, state.spine_id or "", ep)
        before = run.spine(state.spine_id or "")
        stopped = film_stop_message(before, episode=ep) or voices_film_refusal(
            desk, before, episode=ep, run=run
        )
        if stopped:
            raise RuntimeError(stopped)
        for warning in stranded_preflight(
            before, unit=f"ep{ep:02d}", desk=desk, episode=ep
        ):
            print(warning, file=sys.stderr)
        print(f"[film] {next_take_voices_line(desk, run, before)}", file=sys.stderr)
        for line in music_question:
            print(f"[film] {line}", file=sys.stderr)
        key = stages.video_enrol_key(run.prefix, ep, state.video_idempotency_suffix)
        if key in state.reference_mode_keys:
            # Legacy: this key was sent with the removed --reference-mode trial and no admitted
            # job is on the desk to pick up. Never send it again with another body.
            raise RuntimeError(stages.REFERENCE_MODE_REMOVED_RESUME)
        # Only a key the operator chose a flag for (kept across a resume); no flag sends no
        # field and the server's default opening applies (the storyboard since 9 Oct 2026, #694).
        trial: bool | None = None
        if key in state.single_frame_start_keys:
            trial = True
            print(f"[film] {stages.SINGLE_FRAME_START_NOTE}", file=sys.stderr)
        elif key in state.single_frame_start_off_keys:
            trial = False
            print(f"[film] {stages.SINGLE_FRAME_START_OFF_NOTE}", file=sys.stderr)
        state.video_enrolled_suffix = state.video_idempotency_suffix
        save_production(desk, state)
        server_style = server_caption_style(cfg)
        try:
            result = stages.enrol_video(
                run,
                spine_id=state.spine_id or "",
                prompt=state.prompt,
                preset_id=state.preset_id,
                preset_version=state.preset_version,
                caption_style=server_style or SERVER_HOUSE_CAPTION_STYLE,
                api_captions=server_style is not None,
                clip_duration_seconds=cfg.clip_duration_seconds,
                video_idempotency_suffix=state.video_idempotency_suffix,
                poll_deadline_seconds=cfg.poll_video_deadline_seconds,
                episode=ep,
                seed_attempt=seed_attempt_for(desk, episode=ep),
                expected_clips=expected,
                single_frame_start=trial,
                spend_confirmed=spend_confirmed,
            )
        except stages.SingleFrameStartRefused as exc:
            # Nothing was admitted or charged: forget the choice and go back to
            # the spend yes, so `step --confirm-spend` films with the server's default.
            for kept in (
                state.single_frame_start_keys,
                state.single_frame_start_off_keys,
            ):
                if key in kept:
                    kept.remove(key)
            state.video_enrolled_suffix = None
            state.phase = "wait_spend"
            save_production(desk, state)
            _note(
                _episode_dir(desk, ep),
                "Filming refused, nothing charged: opening choice not available.",
            )
            raise RuntimeError(str(exc.code)) from None
        except stages.FilmSpendNotConfirmed as exc:
            state.video_enrolled_suffix = None
            state.phase = "wait_spend"
            save_production(desk, state)
            _note(
                _episode_dir(desk, ep),
                "Filming refused, nothing charged: no explicit yes.",
            )
            raise RuntimeError(str(exc)) from None
        except SystemExit as exc:
            hold = voices_hold_text(getattr(exc, "body", None), desk=desk)
            if hold is None:
                raise
            # fictora-drama #1131: the server holds the film until the human keeps
            # or picks the named voices. Nothing was admitted or charged: back to
            # the spend yes, as above, so `step --confirm-spend` films once the
            # yes is on the server. The kit keeps no list of its own: the server
            # names who it waits on, every time.
            state.video_enrolled_suffix = None
            state.phase = "wait_spend"
            save_production(desk, state)
            _note(
                _episode_dir(desk, ep),
                "Filming waiting on voices, nothing charged.",
            )
            raise RuntimeError(hold) from None
        raw = result["raw_scenes"]
        delivery = result.get("delivery")
    elif cfg.api_captions:
        delivery = stages.fetch_delivery_optional(
            run, str(raw.get("coordinator_job_id") or "")
        )
    return book_filmed_episode(
        desk, run, state, raw, cfg=cfg, paths=paths, delivery=delivery
    )


def book_filmed_episode(
    desk: Path,
    run: DramaApiRunSession,
    state: ProductionState,
    raw: dict[str, Any],
    *,
    cfg: Any,
    paths: list[str],
    delivery: dict[str, Any] | None = None,
) -> StepResult:
    """Collect a filmed episode's takes from its clip record and mark the step's film done.

    What ``step`` does once its film job's takes are in: download each take raw,
    save its take facts, book it, and move the desk to ``complete``. Shared by
    ``collect-takes`` for a film job that stopped moving with every take filmed
    (L-20261006-4), so a collected episode is booked exactly like a filmed one.

    Parameters
    ----------
    desk
        Series desk.
    run
        Session for the episode (reads take facts and the story).
    state
        Production state (saved here).
    raw
        The clip record (:func:`creation.harness.raw_video.raw_clips_record`).
    cfg
        Production config.
    paths
        Files written so far (extended).
    delivery
        The hosted delivery, when hosted captions are on.

    Returns
    -------
    StepResult
        ``complete`` and what was collected.
    """

    ep = state.episode_ordinal
    ep_dir = _episode_dir(desk, ep)
    video_job_id = str(raw.get("coordinator_job_id") or "")
    spine = run.spine(state.spine_id or "")
    save_spine_snapshot(desk, ep, spine)
    got = collect_takes(
        desk,
        run,
        state,
        raw,
        episode=ep,
        clip_seconds=cfg.clip_duration_seconds,
        spine=spine,
    )
    if got.first_url is None:
        raise RuntimeError(
            f"the take job {video_job_id} completed but no take for episode {ep} came back"
        )
    paths.extend(got.paths)
    url = _delivery_video_url(delivery) if delivery else None
    if url:
        fetch = httpx.Client(timeout=300.0)
        try:
            path = download_to_versioned(
                fetch,
                url,
                ep_dir / "takes",
                f"take-ep{ep:02d}-api-captioned",
                default_suffix=".mp4",
            )
        finally:
            fetch.close()
        paths.append(str(path))
    state.last_delivery_url = url or got.first_url
    state.last_video_job_id = video_job_id or None
    state.phase = "complete"
    save_production(desk, state)
    _note(
        ep_dir,
        f"Takes filmed: video job `{video_job_id}`; "
        + "; ".join(got.jobs)
        + f". Booked ${got.booked_usd:.2f}."
        + (f" NOT FILED: {'; '.join(got.unplaced)}." if got.unplaced else ""),
    )
    follow = (
        "arc --list (pick the series arc)" if ep == 1 else f"author --episode {ep + 1}"
    )
    hint = (
        f" Next: run `fictora-produce finish --desk <desk> --episode {ep}` once. The server finishes the whole "
        "episode (captions, sound, hook title, Sokii mark, cover) and the kit downloads it for the human to watch."
    )
    spend = "".join(
        f"{line}\n" for line in cost_lines(read_kit_spend(run, video_job_id))
    )
    return StepResult(
        state.phase,
        f"Episode {ep} filmed: {len(got.takes)} take(s), ${got.booked_usd:.2f} booked. Video job {video_job_id}.{hint}\n"
        + spend
        + "\n".join(f"  {line}" for line in got.jobs + got.on_screen)
        + f"\nNext episode: fictora-produce {follow} --desk <desk>."
        + foreign_warning(got.foreign)
        + unplaced_warning(got.unplaced),
        tuple(paths),
    )


#: The server's answer when a board or take is asked for while the cast plates are not approved on the story.
CAST_NOT_APPROVED = "cast_not_approved"


#: The server's refusal when the brief's locked lines do not fit the episode (fictora-drama).
LOCKED_LINES_OUT_OF_BOUNDS = "locked_lines_out_of_bounds"
#: The server's refusal when a locked line is not in the show's spoken language (fictora-drama #650):
#: "Line N ... is locked in English on a Korean show: give the Korean line ..., or unlock it".
LOCKED_LINE_NOT_IN_SHOW_LANGUAGE = "locked_line_not_in_show_language"
#: The server's stop when a creator's line cannot fit its take and it wrote a fitted version
#: (fictora-drama #962); its job also carries the old ``locked_lines_out_of_bounds`` first.
LINE_NEEDS_CREATOR_CHOICE = line_fit.LINE_NEEDS_CREATOR_CHOICE
#: Draft pauses that are the creator's choice, never a failure: the desk stays at ``new``.
#: The line-fit code comes first: a job that carries it carries the old code too.
LOCKED_LINE_PAUSES = (
    LINE_NEEDS_CREATOR_CHOICE,
    LOCKED_LINES_OUT_OF_BOUNDS,
    LOCKED_LINE_NOT_IN_SHOW_LANGUAGE,
)


def locked_lines_pause_code(message: str) -> str | None:
    """Which locked-line pause a draft failure is (:data:`LOCKED_LINE_PAUSES`), or ``None``."""

    return next((code for code in LOCKED_LINE_PAUSES if code in message), None)


def locked_lines_pause(message: str, *, desk: Path | str = "<desk>") -> str | None:
    """The creator-facing pause for a brief whose locked lines cannot be drafted, or None for any other error.

    The server never shortens, splits, merges, drops or translates a locked
    line: it stops the draft before any writer runs and names each line. Two
    codes pause this way: ``locked_lines_out_of_bounds`` (the lines do not fit
    the episode) and ``locked_line_not_in_show_language`` (a line is locked in
    another language than the show's). The desk stays at ``new``; nothing was drafted.

    Parameters
    ----------
    message
        The draft's failure text (``plan failed authoring_validation_failed: ...``).
    desk
        Series desk, for the commands to paste.

    Returns
    -------
    str | None
        What to tell the creator, or None when the failure is something else.
    """

    code = locked_lines_pause_code(message)
    if code is None:
        return None
    if code == LINE_NEEDS_CREATOR_CHOICE:
        # The proposals did not reach the kit with the failure: the server holds them; show them from there.
        return (
            "PAUSED for the creator: a line does not fit its take and the server wrote a fitted version; "
            "nothing was drafted. Show the creator the server's card word for word: "
            f"`fictora-produce line-fit --desk {desk}`, then run their choice."
        )
    # The server's own words: "<code> at scene_prompt: <refusal>".
    found = re.search(
        rf"{code} at scene_prompt: (.+?)(?: \(\+\d+ more in details\.errors\)| \(details |$)",
        message,
        re.S,
    )
    listed = "\n  " + (found.group(1).strip() if found else message.strip()[:1200])
    if code == LOCKED_LINE_NOT_IN_SHOW_LANGUAGE:
        return (
            "PAUSED for the creator: the brief locks a line word for word in another language than the show's, "
            "so nothing was drafted (the server never translates a locked line)."
            f"{listed}\n"
            "Ask the creator, for each line named: give the line in the show's language, word for word, or "
            "unlock it (take it out of the brief's locked Lines so the writer may write it). Then "
            f"`fictora-produce bind --desk {desk} --prompt <edited brief> ...` and `fictora-produce step` again: "
            "the edited brief is a new draft. `step` with the brief unchanged shows this pause again and drafts "
            "nothing."
        )
    return (
        "PAUSED for the creator: the brief locks its lines word for word and they do not fit this episode, "
        "so nothing was drafted (the server never shortens, splits, merges or drops a locked line)."
        f"{listed}\n"
        "Ask the creator to edit the brief's Lines (shorten a line, or move it to the next episode), then "
        f"`fictora-produce bind --desk {desk} --prompt <edited brief> ...` and `fictora-produce step` again: "
        "the edited brief is a new draft. `step` with the brief unchanged shows this pause again and drafts nothing."
    )


def boards_held_for_pictures(
    desk: Path, state: Any, spine: Mapping[str, Any], *, episode: int
) -> StepResult | None:
    """Stop before the boards when the server says a character's picture holds them.

    Reads ``cast_pictures_owed`` (fictora-drama, 24 Oct 2026), the boards
    gate's own check. A picture still to draw sends the desk back to the
    plates step, which prices it and waits for the spend yes like episode 1's
    Looks; a drawn one waiting for its yes asks for the plates yes. Nothing is
    sent or spent. From an older server (no field) this says nothing.

    Parameters
    ----------
    desk
        Series desk.
    state
        The desk's production state (phase set and saved on a stop).
    spine
        The story as the server returned it.
    episode
        The episode about to be boarded.

    Returns
    -------
    StepResult | None
        The stop, or ``None`` when no picture holds the boards.
    """

    to_draw = (
        cast_owing_pictures(spine, episode=episode)
        if server_pictures_owed(spine) is not None
        else []
    )
    if to_draw:
        state.phase = "ready_cast_enrol"
        save_production(desk, state)
        names = ", ".join(name for _, name in to_draw)
        return StepResult(
            state.phase,
            f"Stopped before the boards; nothing was sent. The server says {names} need a picture first. "
            f"`fictora-produce step` draws it (~${float(STILL_USD) * len(to_draw):.2f}, asks before spending), "
            "then the human approves it with `fictora-produce approve --gate plates`.",
            (),
        )
    waiting = pictures_waiting_for_yes(spine, episode=episode)
    if waiting:
        names = ", ".join(name for _, name in waiting)
        return StepResult(
            state.phase,
            f"Stopped before the boards; nothing was sent. The picture of {names} is drawn and waits for the "
            f"human's yes. After it: `fictora-produce approve --desk {desk} --gate plates --again` ($0, draws "
            "nothing), then `fictora-produce step`.",
            (),
        )
    return None


def reapprove_plates_hint(desk: Path | str = "<desk>") -> str:
    """The fix printed when a step is refused with ``cast_not_approved``.

    Parameters
    ----------
    desk
        Series desk, for a command the operator can paste.

    Returns
    -------
    str
        What to run, in order: re-approve the current plates ($0), put the
        failed step back, run it again.
    """

    return (
        "Fix: the server lost the plates approval (the plates on the desk are unchanged). After the "
        f"human's yes to the same plates: `fictora-produce approve --desk {desk} --gate plates --again` "
        f'($0, draws nothing), then `fictora-produce retry-step --desk {desk} --cause "plates re-approved"`, '
        "then `fictora-produce step`."
    )


def _with_sheet_traits(
    desk: Path, run: Any, spine_id: str, spine: dict[str, Any]
) -> dict[str, Any]:
    """The story once the server's background sheet read has landed, or after a short wait (reads only)."""

    if is_legacy(desk):
        return spine
    return dict(wait_for_plate_traits(lambda: run.spine(spine_id), spine))


def reapprove_plates(desk: Path, *, path: Path | None = None) -> StepResult:
    """Send the plates approval again on the story's current version, outside ``wait_plates``.

    For a story the server says has unapproved plates (``cast_not_approved``)
    though the human approved them and nothing changed. Sends
    ``POST /v1/spines/{id}/cast/approve`` on the current ``spine_version`` with a
    fresh idempotency key, saves the answer and the story (``api/spine.json``),
    and records it on the desk. It draws nothing and costs $0; the phase is
    left as it is.

    Parameters
    ----------
    desk
        Series desk.
    path
        The plate file the human looked at again (recorded on the gate).

    Returns
    -------
    StepResult
        The desk's phase and what to run next (``retry-step`` when a step failed).

    Raises
    ------
    RuntimeError
        When the desk is still at ``wait_plates`` (use the normal approve) or
        the plates were never approved on this desk.
    """

    desk = desk.expanduser().resolve()
    state = load_production(desk)
    if state.phase == "wait_plates":
        raise RuntimeError(
            "The plates are waiting for their first yes: run `fictora-produce approve --gate plates` "
            "without --again."
        )
    if load_series(desk).plates.status != "approved":
        raise RuntimeError(
            "Refused: the plates were never approved on this desk, so there is nothing to approve again. "
            "Show the human the plates first."
        )
    ep = state.episode_ordinal
    ep_dir = _episode_dir(desk, ep)
    tag = f"ep{ep:02d}-reapprove-{uuid.uuid4().hex[:8]}"
    run = _open_run(desk, state)
    try:
        spine = stages.approve_cast(
            run, spine_id=state.spine_id or "", episode=ep, tag=tag
        )
        spine = _with_sheet_traits(desk, run, state.spine_id or "", spine)
    finally:
        run.client.close()
    save_spine_snapshot(desk, ep, spine)
    version = spine.get("spine_version")
    approve_series_gate(
        desk,
        "plates",
        path=str(path) if path else None,
        note=f"approved again ({tag}) on spine_version {version}",
    )
    _note(
        ep_dir,
        f"Plates approved again on the server (`{tag}`, spine_version {version}): same plates, "
        "$0, nothing drawn. Saved api/spine.json.",
    )
    if state.phase == "failed":
        follow = (
            f'Next: `fictora-produce retry-step --desk {desk} --cause "plates re-approved"`, '
            "then `fictora-produce step`."
        )
    else:
        follow = "Next: `fictora-produce step`."
    traits = plate_traits_text(spine, wait_note=not is_legacy(desk))
    return StepResult(
        state.phase,
        f"Plates approved again on spine_version {version} ($0, nothing drawn). {follow}"
        + (f"\n{traits}" if traits else ""),
        (desk / "api" / "spine.json",),
    )


#: Phases before an episode's boards are drawn: nothing to approve again.
_BEFORE_BOARDS = frozenset(
    {"new", "ready_cast_enrol", "wait_plates", "wait_script", "ready_boards_enrol"}
)


def _newest_board(desk: Path, episode: int, take_id: str) -> Path | None:
    found = sorted(
        (desk / f"ep{episode:02d}" / "boards").glob(
            f"board-ep{episode:02d}-{take_id}-v*.png"
        ),
        key=lambda p: int(p.stem.rsplit("-v", 1)[-1] or 0),
    )
    return found[-1] if found else None


def _board_image(
    desk: Path, ep: int, take_id: str, stored: str | None, path: Path | None
) -> Path | None:
    """The board a take's yes records: the file named with --path, else this episode's newest, else the desk's record."""
    return (
        path or _newest_board(desk, ep, take_id) or (desk / stored if stored else None)
    )


def _one_board_path(path: Path | None, ep: int, takes: int) -> None:
    if path is not None and takes > 1:
        raise ValueError(
            f"--path names one board file, but episode {ep} has {takes} takes; "
            "leave it off and each take's newest board is used"
        )


def reapprove_boards(
    desk: Path,
    *,
    path: Path | None = None,
    accept_dim: bool = False,
    episode: int | None = None,
) -> StepResult:
    """Send the board approval to the server again: a board redrawn after its yes, on a desk past the gate.

    ``redraw-board`` sends the desk back to the board gate only from ``wait_board``,
    ``ready_estimate`` or ``wait_spend``; on a desk further on (``ready_video``,
    ``complete``) the new board stayed pending on the server, the desk-only yes
    (``fictora-ops approve``) never reached it, and film was refused
    (``boards_not_approved_for_generation``). This measures the episode's boards
    and approves them on the story's current version under a fresh idempotency
    key (the first approval's key would replay its old answer), records the yes
    on the desk for each take's newest board, and leaves the phase as it is.
    $0, draws nothing.

    Parameters
    ----------
    desk
        Series desk.
    path
        The board file the human looked at (one-take episodes; default each take's newest board).
    accept_dim
        Kept for older servers.
    episode
        The episode whose boards the human looked at (default the desk's current one): an earlier
        episode's redrawn boards on a desk written ahead.

    Returns
    -------
    StepResult
        The unchanged phase and what to run next.

    Raises
    ------
    RuntimeError
        When the episode has no board drawn yet.
    """

    desk = desk.expanduser().resolve()
    state = load_production(desk)
    if episode is not None and episode < 1:
        raise ValueError("--episode is 1 or more")
    current = state.episode_ordinal
    ep = episode if episode is not None else current
    if ep == current and state.phase in _BEFORE_BOARDS:
        raise RuntimeError(
            f"no board drawn for episode {ep} yet (phase {state.phase}): nothing to approve. "
            "Next: fictora-produce step."
        )
    slot = episode_by_ordinal(load_series(desk), ep)
    images: dict[str, Path] = {}
    _one_board_path(path, ep, len(slot.takes))
    for take in slot.takes:
        stored = state.board_paths.get(take.take_id) if ep == current else None
        image = _board_image(desk, ep, take.take_id, stored, path)
        if image is None:
            raise ValueError(
                f"no board on the desk for {take.take_id}; draw it with fictora-produce step, or for a one-take episode pass --path to the board file reviewed"
            )
        images[take.take_id] = image
    tag = f"ep{ep:02d}-boards-reapprove-{uuid.uuid4().hex[:8]}"
    run = _open_run(desk, state)
    try:
        spine = run.spine(state.spine_id or "")
        approve_episode_boards(
            run,
            spine_id=state.spine_id or "",
            spine=spine,
            episode=ep,
            accept_dim=accept_dim,
            idempotency_key=f"{run.prefix}-{tag}",
        )
    finally:
        run.client.close()
    for take_id, image in images.items():
        approve_board(desk, episode=ep, take_id=take_id, image=image)
    version = spine.get("spine_version")
    boards = ", ".join(f"{t} `{p.name}`" for t, p in images.items())
    _note(
        _episode_dir(desk, ep),
        f"Board(s) approved again on the server (`{tag}`, spine_version {version}): {boards}. "
        "$0, nothing drawn.",
    )
    follow = (
        "Next: film the take again if the redraw was for it (`fictora-produce film … --cause …`)."
        if ep != current or state.phase in ("ready_video", "complete")
        else "Next: fictora-produce step."
    )
    return StepResult(
        state.phase,
        f"Board(s) of episode {ep} approved again on the server ({boards}; spine_version {version}); "
        f"phase {state.phase} unchanged. {follow}",
        (),
    )


def approve_gate(
    desk: Path,
    *,
    gate: str,
    path: Path | None = None,
    accept_dim: bool | None = None,
    again: bool = False,
    episode: int | None = None,
) -> StepResult:
    """Record a human gate and run the matching API approve when needed.

    ``again`` sends the plates approval again outside ``wait_plates``
    (:func:`reapprove_plates`). A board yes outside ``wait_board`` (a board
    redrawn after its yes, on a desk past the board gate, even ``complete``),
    with ``again``, or for an ``episode`` other than the desk's current one
    (a desk written ahead), goes to the server too: :func:`reapprove_boards`.
    """

    if again and gate not in ("plates", "board"):
        raise ValueError("--again is for --gate plates or --gate board")
    if again and gate == "plates":
        return reapprove_plates(desk, path=path)
    desk = desk.expanduser().resolve()
    state = load_production(desk)
    other = episode is not None and episode != state.episode_ordinal
    if gate == "board" and (again or other or state.phase != "wait_board"):
        return reapprove_boards(
            desk, path=path, accept_dim=bool(accept_dim), episode=episode
        )
    run = _open_run(desk, state)
    ep = state.episode_ordinal

    try:
        if gate == "plates":
            if state.phase != "wait_plates":
                raise RuntimeError(f"expected wait_plates, got {state.phase}")
            approved_spine = stages.approve_cast(
                run,
                spine_id=state.spine_id or "",
                episode=ep,
                tag=f"ep{ep}" if ep >= 2 else "ep1",
            )
            record = approve_series_gate(
                desk, "plates", path=str(path) if path else None
            )
            # What each approved sheet shows, read once on the server in the
            # background, and where it disagrees with the card (free;
            # plate_traits_print). A short wait for the read, never a hold.
            approved_spine = _with_sheet_traits(
                desk, run, state.spine_id or "", approved_spine
            )
            traits = plate_traits_text(approved_spine, wait_note=not is_legacy(desk))
            traits = f"\n{traits}" if traits else ""
            # A character a later episode brought in is approved after that
            # episode's script yes: go on to its boards.
            if (
                ep >= 2
                and episode_by_ordinal(load_series(desk), ep).script.status
                == "approved"
            ):
                # The script already has its yes: the voices come now, before the boards.
                voices = voices_gate_text(
                    desk, run.spine(state.spine_id or ""), episode=ep, run=run
                )
                voices = f"\n{voices}" if voices else ""
                state.phase = "ready_boards_enrol"
                save_production(desk, state)
                return StepResult(
                    state.phase,
                    f"Plates approved ({record.status}), including episode {ep}'s new character(s). "
                    f"Next: fictora-produce step (boards).{traits}{voices}",
                    (),
                )
            state.phase = "wait_script"
            save_production(desk, state)
            # A desk that drew no look frame is asked its captions at its first plates yes (free, never blocks).
            from io import StringIO

            from creation.caption_preview import caption_style_at_look

            asked = StringIO()
            caption_style_at_look(desk, out=asked)
            captions = (
                f"\n{asked.getvalue().rstrip()}" if asked.getvalue().strip() else ""
            )
            return StepResult(
                state.phase,
                f"Plates approved ({record.status}). Human: approve script lines.{traits}{captions}",
                (),
            )

        if gate == "script":
            if state.phase != "wait_script":
                raise RuntimeError(f"expected wait_script, got {state.phase}")
            spine = stages.approve_script(
                run, spine_id=state.spine_id or "", episode=ep
            )
            save_spine_snapshot(desk, ep, spine)
            record = record_script_gate(desk, episode=ep)
            owing = cast_owing_pictures(spine, episode=ep) if ep >= 2 else []
            if owing:
                # Boards are drawn from the characters' pictures; the server
                # refuses them (cast_not_approved) until a newcomer's is approved.
                state.phase = "ready_cast_enrol"
                save_production(desk, state)
                names = ", ".join(name for _, name in owing)
                return StepResult(
                    state.phase,
                    f"Episode {ep} script approved on the API. New character(s) {names} need a picture before "
                    f"boards: `fictora-produce step` draws it (~${float(STILL_USD) * len(owing):.2f}), then "
                    "the human approves it with `fictora-produce approve --gate plates`.",
                    (),
                )
            state.phase = "ready_boards_enrol"
            save_production(desk, state)
            warning = (
                f"\n!! {record.note}"
                if record.note and record.note.startswith("WARNING")
                else ""
            )
            names = named_cast_stop(spine, episode=ep, desk=str(desk), heads_up=True)
            if names:
                _note(_episode_dir(desk, ep), names)
                warning += f"\n{names}"
            touches = touch_owner_heads_up(spine, episode=ep, desk=str(desk))
            if touches:
                _note(_episode_dir(desk, ep), touches)
                warning += f"\n{touches}"
            camera = locked_camera_line(spine, episode=ep)
            if camera:
                warning += "\n" + camera
            # One step at a time (founder phone test, 22 Oct 2026): Script, then
            # Voices, then Storyboard. The voices are heard and kept now, before
            # the boards; filming still waits for every yes.
            voices = voices_gate_text(desk, spine, episode=ep, run=run)
            if voices:
                return StepResult(
                    state.phase,
                    f"Episode {ep} script approved on the API. Next: the voices (below), then "
                    f"fictora-produce step (boards).{warning}\n{voices}",
                    (),
                )
            return StepResult(
                state.phase,
                f"Episode {ep} script approved on the API. Next: fictora-produce step (boards).{warning}",
                (),
            )

        if gate == "board":
            if state.phase != "wait_board":
                raise RuntimeError(f"expected wait_board, got {state.phase}")
            slot = episode_by_ordinal(load_series(desk), ep)
            _one_board_path(path, ep, len(slot.takes))
            spine = run.spine(state.spine_id or "")
            approve_episode_boards(
                run,
                spine_id=state.spine_id or "",
                spine=spine,
                episode=ep,
                accept_dim=bool(accept_dim),
            )
            recorded: list[str] = []
            for take in slot.takes:
                # The desk's record can still name the last episode's board, so it comes last.
                image = _board_image(
                    desk, ep, take.take_id, state.board_paths.get(take.take_id), path
                )
                if image is None:
                    raise ValueError(
                        f"no board recorded for {take.take_id}; draw it with fictora-produce step, or for a one-take episode pass --path to the board file reviewed"
                    )
                approve_board(desk, episode=ep, take_id=take.take_id, image=Path(image))
                recorded.append(take.take_id)
            state.phase = "ready_estimate"
            save_production(desk, state)
            return StepResult(
                state.phase,
                f"Board(s) approved for episode {ep} ({', '.join(recorded)}). Next: fictora-produce step (estimate).",
                (),
            )

        raise ValueError(f"unknown gate: {gate}")
    finally:
        run.client.close()
