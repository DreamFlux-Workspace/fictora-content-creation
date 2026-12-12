"""``video-model`` sends one request and prints only the server's words."""

from __future__ import annotations

import io
from typing import Any

from creation.video_model import run_video_model


class FakeSession:
    def __init__(self, status: int, body: Any) -> None:
        self.status, self.body = status, body
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.client = type("C", (), {"close": lambda self: None})()

    def post_optional(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        self.calls.append((path, body))
        return self.status, self.body


def _run(status: int, body: Any) -> tuple[int, str, str, FakeSession]:
    session = FakeSession(status, body)
    out, err = io.StringIO(), io.StringIO()
    code = run_video_model(
        "story-1",
        "wan-3-0",
        opener=lambda sid, path: session,
        out=out,
        err=err,
    )
    return code, out.getvalue(), err.getvalue(), session


def test_success_prints_toast_and_lane() -> None:
    code, out, err, session = _run(
        200, {"video_lane": "wan-3-0-creator", "toast": "Moved to Wan 3.0."}
    )
    assert code == 0
    assert out == "Moved to Wan 3.0.\nVideo lane: wan-3-0-creator\n"
    assert err == ""
    assert session.calls == [
        ("/v1/stories/story-1/video-model", {"video_model": "wan_3_0"})
    ]


def test_409_prints_server_message_and_code_unchanged() -> None:
    body = {
        "error": {
            "code": "video_lane_locked",
            "message": "This show already moved.",
        }
    }
    code, out, err, _ = _run(409, body)
    assert code == 2
    assert out == ""
    assert err == "This show already moved. (video_lane_locked)\n"


def test_unstructured_error_prints_status() -> None:
    code, _, err, _ = _run(404, {"detail": "Not Found"})
    assert code == 2
    assert err.startswith("HTTP 404")
