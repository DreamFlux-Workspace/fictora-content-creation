"""Shared fixtures: a real series desk bound to a fake Drama API, and real ffmpeg media for local post."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import no_live_services
from creation import episode_commands, orchestrate
from creation.ops.floor import init_series_desk
from creation.ops.folder import next_versioned_path
from creation.production_state import (
    ProductionState,
    ensure_production,
    load_production,
    save_production,
)
from fake_api import FakeApi, png_bytes, spine_fixture

no_live_services.install()


@pytest.fixture(autouse=True)
def _never_reach_live_services() -> Any:
    """Fail a test that was stopped at a live service, and undo what it put in the environment."""

    before = dict(os.environ)
    no_live_services.blocked.clear()
    yield
    os.environ.clear()
    os.environ.update(before)
    if no_live_services.blocked:
        pytest.fail(no_live_services.blocked[0], pytrace=False)


def stand_in_server_draw(texts: list[str], kind: str) -> list[str]:
    """What the tests take as the server's on-screen text answer (fictora-drama owns the real rule).

    A dash ending a text is drawn as an ellipsis and one between words as a
    comma, enough for the kit's tests to see the server's answer burned as is.
    """

    import re

    out = []
    for text in texts:
        drawn = re.sub(r"[ \t]*[\u2013\u2014]+[ \t]*$", "\u2026", text)
        drawn = re.sub(r"[ \t]*[\u2013\u2014]+[ \t]*", ", ", drawn)
        out.append(drawn)
    return out


@pytest.fixture(autouse=True)
def _server_draws_on_screen_text(request: pytest.FixtureRequest) -> Any:
    """The server draws every caption and title (creation.on_screen_text); tests stand in for it.

    Mark a test ``real_on_screen_text`` to exercise the HTTP path instead.
    """

    if request.node.get_closest_marker("real_on_screen_text") is not None:
        yield
        return
    from creation.on_screen_text import drawer_override

    with drawer_override(stand_in_server_draw):
        yield


@pytest.fixture(autouse=True)
def _caption_server_is_older_by_default(request: pytest.FixtureRequest) -> Any:
    """Tests stay offline: the caption layout and check routes answer as an older server (404).

    ``finish``/``caption`` then lay captions out with the kit's own fallback and
    the take check reads the caption file itself, as before fictora-drama #1029.
    Mark a test ``real_caption_server`` to leave the routes to the test.
    """

    if request.node.get_closest_marker("real_caption_server") is not None:
        yield
        return
    from creation.caption_server import server_override

    with server_override(lambda path, body: (404, {"detail": "Not Found"})):
        yield


@pytest.fixture
def desk(tmp_path: Path) -> Path:
    """A 15s desk with episode 1 drafted (spine ``sp1``), ready for later stages."""

    path = init_series_desk(tmp_path, "Closing Time", band="15s", episode_count=1)
    state = ensure_production(
        path,
        prompt="A shop at closing time.",
        preset_id="modern-romance",
        preset_version="2",
        # An H3 desk, like every desk made before the server picked the lane (4 Nov 2026).
        video_lane="minimax-h3",
    )
    state.spine_id = "sp1"
    save_production(path, state)
    return path


@pytest.fixture
def api(desk: Path, monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    """The fake API every command on ``desk`` talks to; downloads write a tiny real PNG/MP4."""

    fake = FakeApi(desk / "ep01" / "api", spine=spine_fixture())
    monkeypatch.setattr(orchestrate, "_open_run", lambda _desk, _state: fake)
    monkeypatch.setattr(episode_commands, "_open_run", lambda _desk, _state: fake)

    def download(
        client: Any,
        url: str,
        directory: Path,
        stem: str,
        *,
        default_suffix: str = ".png",
    ) -> Path:
        suffix = ".mp4" if url.endswith(".mp4") else default_suffix
        directory.mkdir(parents=True, exist_ok=True)
        target = next_versioned_path(directory, stem, suffix)
        target.write_bytes(png_bytes() if suffix == ".png" else b"mp4")
        fake.events.append(("download", {"url": url, "path": str(target)}))
        return target

    monkeypatch.setattr(orchestrate, "download_to_versioned", download)
    return fake


def turbo_take_usd(seconds: float = 15.0) -> float:
    """What an H3 Max Turbo 768P take costs now: $0.02/s through 2026-09-30, $0.04/s after, on fal's day."""

    from creation.prices import fal_billing_day

    rate = 0.02 if fal_billing_day() <= date(2026, 9, 30) else 0.04
    return round(rate * max(seconds, 5.0), 2)


#: A shown plates price high enough for any fixture's cast and objects.
ANY_PLATES_PRICE = 5.00

#: Plate and board prices ``step`` has shown (``step --confirm-spend`` needs one on new desks).
SHOWN_PRICES = {
    f"{kind}-ep{episode:02d}": 0.30 if kind == "boards" else ANY_PLATES_PRICE
    for kind in ("plates", "boards")
    for episode in range(1, 6)
}


def set_phase(desk: Path, phase: str, **fields: Any) -> None:
    """Move the desk's phase machine (test setup only)."""

    state = load_production(desk)
    state.phase = phase  # type: ignore[assignment]
    for key, value in fields.items():
        setattr(state, key, value)
    save_production(desk, state)


# --- local post (finish, voice, revoice) ------------------------------------------------

needs_ffmpeg = pytest.mark.skipif(
    not shutil.which("ffmpeg"), reason="ffmpeg not installed"
)

SPINE = {
    "spine_id": "spine_test",
    "spine_version": "sha256:" + "0" * 64,
    "microdrama_genre": "urban_romance",
    "episode_summaries": [{"episode_id": "episode_01", "ordinal": 1}],
    "cast": [
        {
            "cast_id": "cast_kenji",
            "name": "Kenji",
            "voice_brief": {"provider_voice": "Roger"},
        },
        {
            "cast_id": "cast_aya",
            "name": "Aya",
            "voice_brief": {"provider_voice": "Laura"},
        },
    ],
    "beats": [
        {
            "episode_id": "episode_01",
            "dialogue_lines": [
                {"line_id": "l1", "cast_id": "cast_kenji", "text": "Wait for me here."},
                {"line_id": "l2", "cast_id": "cast_aya", "text": "Not tonight."},
            ],
        }
    ],
}


def make_take(path: Path, *, seconds: float = 5.0, tones: tuple[tuple[float, float, int], ...] = ((1.0, 2.0, 440),),
              size: str = "192x336", colour: str = "gray") -> Path:  # fmt: skip
    """A test take: flat colour picture, sine tones in the given windows, silence elsewhere."""

    path.parent.mkdir(parents=True, exist_ok=True)
    inputs: list[str] = [
        "-f",
        "lavfi",
        "-i",
        f"color=c={colour}:s={size}:d={seconds}:r=24",
    ]
    graph = []
    for index, (start, end, freq) in enumerate(tones, start=1):
        inputs += ["-f", "lavfi", "-i", f"sine=f={freq}:d={seconds}:sample_rate=48000"]
        graph.append(
            f"[{index}:a]volume='if(between(t,{start},{end}),0.5,0)':eval=frame[t{index}]"
        )
    labels = "".join(f"[t{i}]" for i in range(1, len(tones) + 1))
    graph.append(f"{labels}amix=inputs={len(tones)}:normalize=0[a]")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(graph), "-map", "0:v", "-map", "[a]",
         "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)],
        check=True,
    )  # fmt: skip
    return path


def make_tone(
    path: Path, *, seconds: float = 1.0, freq: int = 660, volume: float = 0.5
) -> Path:
    """A plain sine audio file."""

    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=f={freq}:d={seconds}:sample_rate=48000",
         "-af", f"volume={volume}", str(path)],
        check=True,
    )  # fmt: skip
    return path


@pytest.fixture
def post_desk(tmp_path: Path) -> Path:
    """Local post tests: a series desk bound to ``spine_test`` with the spine saved under ``ep01/api``."""

    made = init_series_desk(
        tmp_path, "Post Test", band="15s", episode_count=1, day=date(2026, 10, 6)
    )
    state = ProductionState(
        session_id="content-ops-test",
        prompt="p",
        preset_id="x",
        preset_version="1",
        spine_id="spine_test",
        video_lane="minimax-h3",
    )
    save_production(made, state)
    api = made / "ep01" / "api"
    api.mkdir(parents=True, exist_ok=True)
    (api / "03_spine.json").write_text(json.dumps(SPINE), encoding="utf-8")
    (made / "ep01" / "takes").mkdir(exist_ok=True)
    return made


# --- synthetic pictures for the local edit tools (deboard, trim, freeze, tempo, soften) -----------

EDIT_SIZE = (96, 168)


def board_array(width: int = EDIT_SIZE[0], height: int = EDIT_SIZE[1]) -> Any:
    """A 4x2 mosaic of flat colours: stands in for a storyboard grid."""

    import numpy as np

    grid = np.zeros((height, width, 3), dtype=np.uint8)
    colours = [(230, 40, 40), (40, 230, 40), (40, 40, 230), (230, 230, 40),
               (40, 230, 230), (230, 40, 230), (250, 250, 250), (10, 10, 10)]  # fmt: skip
    for index, colour in enumerate(colours):
        row, col = divmod(index, 2)
        grid[
            row * height // 4 : (row + 1) * height // 4,
            col * width // 2 : (col + 1) * width // 2,
        ] = colour
    return grid


def shot_frames(count: int, tint: tuple[int, int, int], *, start: int = 0,
                width: int = EDIT_SIZE[0], height: int = EDIT_SIZE[1]) -> list[Any]:  # fmt: skip
    """``count`` frames of a slowly drifting tinted gradient (gentle motion, no cut inside)."""

    import numpy as np

    x = np.linspace(0, 1, width)[None, :, None]
    y = np.linspace(0, 1, height)[:, None, None]
    frames = []
    for index in range(count):
        value = 0.5 + 0.25 * np.sin(2 * np.pi * (x + (start + index) * 0.02)) + 0.25 * y
        frames.append(
            np.clip(value * np.array(tint)[None, None, :], 0, 255).astype(np.uint8)
        )
    return frames


def write_frames(path: Path, frames: list[Any], *, fps: int = 24,
                 tones: tuple[tuple[float, float, int], ...] | None = None, tone: int = 440) -> Path:  # fmt: skip
    """Encode RGB frames with sound: one steady sine (``tone``), or sine tones in windows (``tones``)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    height, width = frames[0].shape[:2]
    seconds = len(frames) / fps
    inputs = [
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
    ]
    if tones:
        graph = []
        for index, (start, end, freq) in enumerate(tones, start=1):
            inputs += [
                "-f",
                "lavfi",
                "-i",
                f"sine=f={freq}:d={seconds}:sample_rate=48000",
            ]
            graph.append(
                f"[{index}:a]volume='if(between(t,{start},{end}),0.5,0)':eval=frame[t{index}]"
            )
        labels = "".join(f"[t{i}]" for i in range(1, len(tones) + 1))
        graph.append(f"{labels}amix=inputs={len(tones)}:normalize=0[a]")
        audio = ["-filter_complex", ";".join(graph), "-map", "0:v", "-map", "[a]"]
    else:
        inputs += ["-f", "lavfi", "-i", f"sine=f={tone}:d={seconds}:sample_rate=48000"]
        audio = ["-map", "0:v", "-map", "1:a"]
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *inputs, *audio, "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-t", f"{seconds}", str(path)],
        input=b"".join(frame.tobytes() for frame in frames), check=False, capture_output=True,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr.decode()[-400:]
    return path


@pytest.fixture
def real_ocr() -> str:
    """The ``tesseract`` command; the test is skipped on a machine without it."""

    from creation.post import take_text

    found = take_text.tesseract_bin()
    if found is None:
        pytest.skip("tesseract is not installed")
    return found


@pytest.fixture(autouse=True)
def _house_face_installed_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Burns behave as on a laptop with Arial, whatever fonts the test machine has.

    CI has no Arial, so the bundled-face burn (``captions.burnable_ass``) would
    rename the burned file and the golden "runs the commands it always ran"
    tests would compare machines, not code paths. A test of a laptop without
    Arial passes ``house_face=False`` itself (``test_caption_one_face.py``).
    """

    from creation import captions

    monkeypatch.setattr(captions, "house_face_on_this_laptop", lambda: True)


@pytest.fixture(autouse=True)
def _no_show_finals_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from creation.post import final_approval

    no_finals = final_approval.ShowFinals()
    monkeypatch.setattr(final_approval, "show_finals", lambda desk, **_k: no_finals)


@pytest.fixture(autouse=True)
def _no_continue_read_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from creation import story_continue

    monkeypatch.setattr(story_continue, "read_continue", lambda desk, **_k: None)


@pytest.fixture(autouse=True)
def _no_take_card_read_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """review reads the take's line check from the server; tests stay offline unless marked ``real_take_card``."""

    if request.node.get_closest_marker("real_take_card") is not None:
        return
    from creation.post import server_finish

    monkeypatch.setattr(
        server_finish, "server_take_card", lambda *_a: (None, "not read offline")
    )


@pytest.fixture(autouse=True)
def _no_spine_read_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """finish and caption read the current spine from the server; tests stay offline and use the desk's copy.

    A test that checks the read passes ``spine_fetcher`` itself.
    """

    from creation import captions

    monkeypatch.setattr(captions, "api_spine_fetcher", lambda desk, episode: None)


@pytest.fixture(autouse=True)
def _no_ocr_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep finish/review tests fast and the same on every machine: no OCR unless a test asks for ``real_ocr``."""

    if "real_ocr" in request.fixturenames:
        return
    from creation.post import take_text

    monkeypatch.setattr(take_text, "tesseract_bin", lambda: None)


@pytest.fixture
def voice_gate() -> None:
    """Ask for the real voices gate (see ``_voices_gate_off_by_default``)."""


@pytest.fixture(autouse=True)
def _voices_gate_off_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests of filming, the estimate and the plates yes predate the voices gate: it is off unless a test
    asks for ``voice_gate`` (tests/test_voice_gate.py), so their desks need no voice yes and their
    messages and request logs stay as they were.
    """

    if "voice_gate" in request.fixturenames:
        return
    from creation import episode_commands, orchestrate

    monkeypatch.setattr(orchestrate, "voices_film_refusal", lambda *a, **k: None)
    monkeypatch.setattr(orchestrate, "voices_gate_text", lambda *a, **k: "")
    monkeypatch.setattr(orchestrate, "voices_pending_for_film", lambda *a, **k: [])
    monkeypatch.setattr(episode_commands, "voices_film_refusal", lambda *a, **k: None)
    # Voices decided first (new desks): the stops before plates, boards and `author`.
    monkeypatch.setattr(orchestrate, "voices_first_refusal", lambda *a, **k: None)
    monkeypatch.setattr(
        episode_commands, "voices_unconfirmed_stop", lambda *a, **k: None
    )


@pytest.fixture(autouse=True)
def _no_desk_pitch_carry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Paid steps carry an old desk pitch yes to the server first; tests have no server for it."""

    from creation import episode_commands, orchestrate

    monkeypatch.setattr(orchestrate, "carry_before_paid_step", lambda *a, **k: None)
    monkeypatch.setattr(
        episode_commands, "carry_before_paid_step", lambda *a, **k: None
    )


@pytest.fixture(autouse=True)
def _offline_impact_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    """``finish``'s impact step never asks the real server: no take job, so the kit's copy plans it.

    A test that wants the server's plan passes its own ``impact_planner``.
    """

    monkeypatch.setattr("creation.post.finish.api_impact_planner", lambda *_a: None)


@pytest.fixture
def server_cover() -> None:
    """Ask for finish's real cover step (see ``_no_server_cover_by_default``)."""


@pytest.fixture(autouse=True)
def _no_server_cover_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``finish`` and ``join`` never upload or ask the real server for a cover: no cover is saved.

    A test of the cover asks for ``server_cover`` (tests/test_episode_cover.py) and fakes the API itself.
    """

    if "server_cover" in request.fixturenames:
        return
    from creation.post import episode_cover

    def offline(*_a: object, **_k: object) -> episode_cover.SavedCover:
        return episode_cover.SavedCover(None, "no cover in tests")

    monkeypatch.setattr("creation.post.finish.fetch_episode_cover", offline)
    monkeypatch.setattr(episode_cover, "fetch_episode_cover", offline)


def serve_story(
    monkeypatch: pytest.MonkeyPatch, story: Any = lambda: json.loads(json.dumps(SPINE))
) -> None:
    """``open_api`` reads ``story()`` as the server's current story (the post tests' own by default)."""

    from types import SimpleNamespace

    from creation.post import desk

    run = SimpleNamespace(
        spine=lambda _id: story(), client=SimpleNamespace(close=lambda: None)
    )
    monkeypatch.setattr(desk, "open_api", lambda *_a, **_k: run)
