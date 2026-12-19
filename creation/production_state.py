"""Desk-bound production state for API orchestration."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

Phase = Literal[
    "new",
    "ready_cast_enrol",
    "wait_plates",
    "wait_script",
    "ready_boards_enrol",
    "wait_board",
    "ready_estimate",
    "wait_spend",
    "ready_video",
    "complete",
    "failed",
]

PRODUCTION_FILENAME = "production.json"


@dataclass
class ProductionState:
    """API orchestration state for one episode on a series desk."""

    session_id: str
    prompt: str
    preset_id: str
    preset_version: str
    #: ``model_overrides.video`` sent on the draft that creates the story; never sent once the
    #: story exists, where the server owns the lane. ``None`` on a new desk that named no lane:
    #: the server picks, and the lane it reports is recorded here for prices and labels
    #: (:meth:`remember_story_lane`).
    video_lane: str | None = None
    #: ``model_overrides.video_quality`` sent on the same draft; never sent once the story exists.
    video_quality: str | None = None
    episode_ordinal: int = 1
    band: str = "15s"
    spine_id: str | None = None
    phase: Phase = "new"
    estimate_usd: float | None = None
    last_delivery_url: str | None = None
    last_error: str | None = None
    #: The phase whose ``step`` failed (``ready_boards_enrol`` ...) while ``phase`` is ``failed``; ``retry-step`` restores it.
    failed_phase: str | None = None
    exposure_accept_dim: bool = False
    video_idempotency_suffix: str = ""
    last_video_job_id: str | None = None
    #: The retry suffix the in-flight video job was enrolled with (resume only that job).
    video_enrolled_suffix: str | None = None
    #: Stable per-desk prefix for idempotency keys of resumable units (author, board redraw).
    idempotency_prefix: str = ""
    #: Resumable paid/queued units: unit -> ``{"key", "job_id"}``. Re-running reuses the key or polls the job.
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Finished attempts per unit (a new attempt gets a new key).
    attempts: dict[str, int] = field(default_factory=dict)
    #: Newest board file per take on the current episode (``t1`` -> path relative to the desk).
    board_paths: dict[str, str] = field(default_factory=dict)
    #: Frame-brief digest per drawn board (``ep01-t1``), to warn when a redraw would draw the same briefs.
    board_digests: dict[str, str] = field(default_factory=dict)
    #: What each drawn board (``ep01-t1``) was drawn from: frames, beats, look notes, plates
    #: (``spine_view.board_inputs``). ``redraw-board`` stops before paying when none changed.
    board_inputs: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Boards (``ep01-t1``) the server said no longer match the story (a cascade's
    #: ``stale_storyboard_sets``); cleared when the board is drawn again.
    boards_stale: list[str] = field(default_factory=list)
    #: Series arcs offered by the episode-2 brief (``arc --list``) and the one kept (``arc --pick``).
    arc_options: list[dict[str, Any]] = field(default_factory=list)
    series_arc: dict[str, Any] | None = None
    #: Prices ``step`` showed for plates or boards (``plates-ep01`` / ``boards-ep02`` -> USD);
    #: ``step --confirm-spend`` draws them only after one (desks from 6 Oct 2026).
    drawing_estimates: dict[str, float] = field(default_factory=dict)
    #: Endpoint and resolution the server last said this story films on (a batch estimate's
    #: ``cost_estimate`` or a take's facts). ``None`` until one answer names it; the desk then
    #: prices the lane pin's default (H3 Max Turbo for ``minimax-h3``).
    video_endpoint_id: str | None = None
    video_resolution: str | None = None
    #: The server's own name for that video model (the estimate's ``lane_label``, newer servers
    #: only), so price lines name a model the kit's table does not know. Left out of the file
    #: while ``None``, so older desks keep their ``production.json`` as before.
    video_lane_label: str | None = None
    #: The episode steer `rewrite` last added, per episode id (``{note_id, text}``): the next
    #: `rewrite` of that episode removes it first, so the kit's directions do not pile up.
    rewrite_notes: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Film keys ``step`` sends with ``--single-frame-start`` (``single_frame_start: true``):
    #: a resume under the same key sends the same body. Left out of the file while empty,
    #: so a desk that never used the flag keeps its ``production.json`` as before.
    single_frame_start_keys: list[str] = field(default_factory=list)
    #: Film keys ``step`` sends with ``--no-single-frame-start`` (``single_frame_start: false``,
    #: the storyboard opening, said explicitly; the default again since 9 Oct 2026). Kept and left out of the file
    #: while empty exactly like ``single_frame_start_keys``.
    single_frame_start_off_keys: list[str] = field(default_factory=list)
    #: Legacy, read only: film keys ``step`` sent with the removed ``--reference-mode`` trial
    #: (8 Oct 2026, a copy desk or two). Never added to any more; ``step`` refuses to send such a
    #: key again (the server no longer accepts the body it was first sent with). Left out of the
    #: file while empty, like ``single_frame_start_keys``.
    reference_mode_keys: list[str] = field(default_factory=list)
    #: The plates step's enrol key ending per episode (``ep01`` -> ``-o1a2b3c4d`` or ``""``), saved
    #: before the send so a re-run while that job is in flight sends the same key; dropped once the
    #: job is done. Left out of the file while empty, like ``single_frame_start_keys``.
    plates_key_salts: dict[str, str] = field(default_factory=dict)

    def server_lane(self) -> tuple[str, str] | None:
        """Return ``(endpoint, resolution)`` the server last named, or ``None``."""

        if not self.video_endpoint_id:
            return None
        return self.video_endpoint_id, self.video_resolution or "768P"

    def remember_server_lane(
        self, lane: tuple[str, str] | None, *, label: str | None = None
    ) -> None:
        """Record the endpoint (and the server's name for it) an answer named (no-op when it named none)."""

        if lane is not None:
            self.video_endpoint_id, self.video_resolution = lane
        if label:
            self.video_lane_label = label

    def remember_story_lane(self, spine: Any) -> bool:
        """Follow the lane the server reports for the story (``spine.video_lane``); ``True`` if the desk's changed.

        The server owns the lane. A desk that named none takes the server's pick; a desk whose
        saved lane differs (the server moved the show) takes the new one and drops the endpoint,
        resolution and label the old lane left, which the next estimate names again. This only
        feeds prices and labels: an existing story's calls never send the lane.
        """

        if not isinstance(spine, dict):
            return False
        lane = spine.get("video_lane")
        if not isinstance(lane, str) or not lane.strip():
            return False
        lane = lane.strip()
        if lane == self.video_lane:
            return False
        if self.video_lane:
            self.video_endpoint_id = self.video_resolution = self.video_lane_label = (
                None
            )
        self.video_lane = lane
        return True

    @staticmethod
    def new_session_id(desk_slug: str) -> str:
        """Return the session id for a new desk: ``FICTORA_DRAMA_GENERATION_SESSION_ID`` when set, else a fresh one."""

        chosen = env_session_id()
        if chosen:
            return chosen
        slug = desk_slug.replace("/", "-")[:24]
        return f"content-ops-{slug}-{uuid.uuid4().hex[:8]}"


def env_session_id() -> str | None:
    """The operator's ``FICTORA_DRAMA_GENERATION_SESSION_ID``, or ``None`` when unset or blank."""

    return (os.environ.get("FICTORA_DRAMA_GENERATION_SESSION_ID") or "").strip() or None


def production_path(desk: Path) -> Path:
    """Return ``production.json`` on the desk root."""

    return desk.expanduser().resolve() / PRODUCTION_FILENAME


def api_dir_for_episode(desk: Path, episode_ordinal: int) -> Path:
    """Return ``epNN/api`` under the desk."""

    slug = f"ep{episode_ordinal:02d}"
    return desk / slug / "api"


def load_production(desk: Path) -> ProductionState:
    """Load production state from the desk.

    Raises
    ------
    FileNotFoundError
        When ``production.json`` is missing.
    """

    path = production_path(desk)
    raw = json.loads(path.read_text(encoding="utf-8"))
    known = {f.name for f in fields(ProductionState)}
    state = ProductionState(
        **{key: value for key, value in raw.items() if key in known}
    )
    if not state.idempotency_prefix:
        state.idempotency_prefix = (
            f"{desk.expanduser().resolve().name[:24]}-{uuid.uuid4().hex[:6]}"
        )
    return state


def start_episode(state: ProductionState, episode_ordinal: int) -> None:
    """Point the desk's phase machine at a newly written episode (its lines wait for the script gate).

    Series-level fields (session, spine, preset, arc, board digests) are kept;
    the per-episode ones (estimate, take, retry suffix, error) are cleared.

    Parameters
    ----------
    state
        Production state, mutated in place.
    episode_ordinal
        The episode that was just written.
    """

    state.episode_ordinal = episode_ordinal
    state.phase = "wait_script"
    state.estimate_usd = None
    state.last_delivery_url = None
    state.last_error = None
    state.exposure_accept_dim = False
    state.video_idempotency_suffix = ""
    state.video_enrolled_suffix = None
    state.last_video_job_id = None
    state.board_paths = {}


def paid_key_prefix(
    desk: Path, state: ProductionState, fallback: str, *, scope: str = ""
) -> str:
    """Return the idempotency prefix a paid request is sent under: fixed by the desk.

    A run that lost the server's reply and is run again sends the same key, so
    the server answers with the job it already has (in flight or done) instead
    of starting, and charging, a second one. The server forgets a key whose job
    failed, so a fixed key never pins a dead job (fictora-drama
    ``_live_enrolment_replay``). On every desk: it changes nothing a viewer
    sees, so desks created before 6 Oct 2026 have it too (founder, 7 Oct 2026).

    Parameters
    ----------
    desk
        Series desk.
    state
        Production state (its ``idempotency_prefix`` is fixed for the desk).
    fallback
        The run's own prefix, used only when the desk has no prefix saved yet.
    scope
        What the key is for (``step``), so two commands never share one; empty
        for a caller whose keys already name themselves (``-music-note-<id>``).

    Returns
    -------
    str
        ``<desk prefix>-<scope>`` (``<desk prefix>`` without a scope), or ``fallback``.
    """

    # Every desk, older ones included (founder, 7 Oct 2026): it only stops a second charge.
    if not state.idempotency_prefix:
        return fallback
    return f"{state.idempotency_prefix}-{scope}" if scope else state.idempotency_prefix


def save_production(desk: Path, state: ProductionState) -> None:
    """Persist production state."""

    path = production_path(desk)
    data = asdict(state)
    for trial in (
        "single_frame_start_keys",
        "single_frame_start_off_keys",
        "reference_mode_keys",
        "plates_key_salts",
    ):
        if not data[trial]:
            del data[trial]
    if data.get("video_lane_label") is None:
        data.pop("video_lane_label", None)
    if data.get("video_quality") is None:
        data.pop("video_quality", None)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def ensure_production(
    desk: Path,
    *,
    prompt: str,
    preset_id: str,
    preset_version: str,
    video_lane: str | None = None,
    episode_ordinal: int = 1,
    band: str = "15s",
    video_quality: str | None = None,
) -> ProductionState:
    """Create or update production binding on a desk."""

    desk = desk.expanduser().resolve()
    if production_path(desk).is_file():
        state = load_production(desk)
        state.prompt = prompt.strip()
        state.preset_id = preset_id
        state.preset_version = preset_version
        # ``None`` names no lane: the saved one (the server's report, or an operator pin) stays.
        state.video_lane = video_lane or state.video_lane
        state.video_quality = video_quality or state.video_quality
        state.episode_ordinal = episode_ordinal
        state.band = band
        save_production(desk, state)
        return state
    session_id = ProductionState.new_session_id(desk.name)
    state = ProductionState(
        session_id=session_id,
        prompt=prompt.strip(),
        preset_id=preset_id,
        preset_version=preset_version,
        video_lane=video_lane,
        video_quality=video_quality,
        episode_ordinal=episode_ordinal,
        band=band,
    )
    save_production(desk, state)
    return state
