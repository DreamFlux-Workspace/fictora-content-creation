from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import pytest

from creation.production_state import ProductionState, save_production
from creation.video_model import NOT_OWNER_HINT, run_video_model


class FakeSession:
    def __init__(
        self,
        status: int = 200,
        body: Any = None,
        raises: Exception | None = None,
        spine: tuple[int, Any] = (200, {"story_id": "story_first spine"}),
    ) -> None:
        self.status, self.body, self.raises, self.spine = status, body, raises, spine
        self.reads: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self.client = self

    def close(self) -> None:
        self.closed = True

    def get_optional(self, path: str) -> tuple[int, Any]:
        self.reads.append(path)
        return self.spine

    def post_optional(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        self.calls.append((path, body))
        if self.raises is not None:
            raise self.raises
        return self.status, self.body


@pytest.fixture
def desk(tmp_path: Path) -> Path:
    save_production(
        tmp_path,
        ProductionState("owner-session", "a story", "preset", "1", spine_id="story 1"),
    )
    return tmp_path


def _run(desk: Path, session: FakeSession) -> tuple[int, str, str, list[str]]:
    out, err = io.StringIO(), io.StringIO()
    sessions: list[str] = []

    def opener(session_id: str, _out_dir: Path) -> FakeSession:
        sessions.append(session_id)
        return session

    code = run_video_model(desk, "wan-3-0", opener=opener, out=out, err=err)
    return code, out.getvalue(), err.getvalue(), sessions


def test_the_desks_owner_session_moves_its_story_and_prints_the_server_answer(
    desk: Path,
) -> None:
    session = FakeSession(
        200, {"video_lane": "wan-3.0", "toast": "Moved to the earlier model"}
    )
    code, out, err, sessions = _run(desk, session)
    assert (code, out, err) == (
        0,
        "Moved to the earlier model\nVideo lane: wan-3.0\n",
        "",
    )
    assert sessions == ["owner-session"]
    assert session.reads == ["/v1/spines/story%201"]
    assert session.calls == [
        ("/v1/stories/story_first%20spine/video-model", {"video_model": "wan_3_0"})
    ]
    assert session.closed


def test_a_refusal_prints_the_servers_code_and_message(desk: Path) -> None:
    body = {
        "error": {
            "code": "video_model_not_on_happywan",
            "message": "This story is not on HappyWan.",
        }
    }
    code, out, err, _ = _run(desk, FakeSession(409, body))
    assert (code, out) == (2, "")
    assert (
        err == "HTTP 409: video_model_not_on_happywan: This story is not on HappyWan.\n"
    )


def test_a_story_the_desk_does_not_own_says_who_can_move_it(desk: Path) -> None:
    body = {
        "error": {
            "code": "story_not_found",
            "message": "Story is not available: story 1",
        }
    }
    code, _, err, _ = _run(desk, FakeSession(404, body))
    assert code == 2
    assert err.endswith(NOT_OWNER_HINT + "\n")


def test_an_answer_without_a_lane_is_not_done(desk: Path) -> None:
    code, out, err, _ = _run(desk, FakeSession(200, {}))
    assert (code, out) == (2, "")
    assert err.startswith("HTTP 200")


def test_an_unreachable_server_is_not_done_and_closes_the_client(desk: Path) -> None:
    session = FakeSession(raises=httpx.ConnectError("down"))
    code, _, err, _ = _run(desk, session)
    assert code == 2
    assert "could not be reached" in err
    assert session.closed


def test_a_folder_that_is_not_a_desk_sends_nothing(tmp_path: Path) -> None:
    session = FakeSession(200, {"video_lane": "wan-3.0"})
    code, _, err, sessions = _run(tmp_path / "missing", session)
    assert code == 2
    assert "Nothing was sent" in err
    assert sessions == []


def test_the_story_id_comes_from_the_servers_spine_read_or_nothing_is_sent(
    desk: Path,
) -> None:
    session = FakeSession(
        200, {"video_lane": "wan-3.0"}, spine=(200, {"spine_id": "story 1"})
    )
    code, _, err, _ = _run(desk, session)
    assert code == 2
    assert "did not name" in err
    assert session.calls == []
    assert session.closed
