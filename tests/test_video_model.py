from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import pytest

from creation.production_state import ProductionState, save_production
from creation.video_model import NOT_OWNER_HINT, run_video_model


VM_PATH = "/v1/stories/story_first%20spine/video-model"

OFFER = {
    "video_lane": "happywan",
    "title": "Video model",
    "applies_note": "Applies to episodes you haven't filmed yet.",
    "models": [
        {
            "video_model": "happywan",
            "lane_id": "happywan",
            "label": "HappyWan",
            "note": "Fast.",
            "current": True,
            "qualities": [
                {"id": "standard", "label": "Standard", "note": "Plain."},
                {
                    "id": "full_1080p",
                    "label": "Full 1080p",
                    "note": "Sharper.",
                    "price_note": "Uses about 4 times the credits of Standard",
                },
            ],
        },
        {
            "video_model": "seedance_2_5",
            "lane_id": "seedance-2.5",
            "label": "Seedance 2.5",
            "note": "Richer.",
            "current": False,
            "price_note": "Uses about 4 times as many credits as HappyWan.",
            "qualities": [],
        },
        {
            "video_model": "wan_3_0",
            "lane_id": "wan-3.0",
            "label": "Wan 3.0",
            "current": False,
            "qualities": [],
        },
    ],
}
FULL_HD = {
    "id": "full_1080p",
    "label": "Full 1080p",
    "note": "Filmed at 1080p from the start, for the sharpest faces and details.",
    "price_note": "Uses about 4 times the credits of Standard",
}
STANDARD = {
    "id": "standard",
    "label": "Standard",
    "note": "Filmed smaller, then sharpened to 1080p.",
}
KLING_OFFER = {
    "video_lane": "kling-4.5",
    "video_quality": "full_1080p",
    "title": "Video model",
    "quality_title": "Video quality",
    "applies_note": "Applies to episodes you haven't filmed yet.",
    "models": [
        {
            "video_model": "happywan",
            "lane_id": "happywan",
            "label": "HappyWan",
            "note": "Films with its own voices and music.",
            "current": False,
            "qualities": [STANDARD, FULL_HD],
        },
        {
            "video_model": "kling_4_5",
            "lane_id": "kling-4.5",
            "label": "Kling 4.5",
            "note": "Films each take from its own drawn pictures, and keeps your characters' saved voices.",
            "current": True,
            "qualities": [STANDARD, FULL_HD],
        },
    ],
}
NO_ROUTE = {"detail": "Not Found"}


class FakeSession:
    def __init__(
        self,
        status: int = 200,
        body: Any = None,
        raises: Exception | None = None,
        spine: tuple[int, Any] = (200, {"story_id": "story_first spine"}),
        offer: tuple[int, Any] = (200, OFFER),
        preview: tuple[int, Any] | None = None,
    ) -> None:
        self.status, self.body, self.raises, self.spine = status, body, raises, spine
        self.offer, self.preview = offer, preview
        self.reads: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self.client = self

    def close(self) -> None:
        self.closed = True

    def get_optional(self, path: str) -> tuple[int, Any]:
        self.reads.append(path)
        return self.offer if path == VM_PATH else self.spine

    def post_optional(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        self.calls.append((path, body))
        if self.raises is not None:
            raise self.raises
        if body.get("preview") and self.preview is not None:
            return self.preview
        if body.get("preview"):
            return 200, {"video_lane": "x"}
        return self.status, self.body


@pytest.fixture
def desk(tmp_path: Path) -> Path:
    save_production(
        tmp_path,
        ProductionState("owner-session", "a story", "preset", "1", spine_id="story 1"),
    )
    return tmp_path


def _run(
    desk: Path,
    session: FakeSession,
    target: str | None = "wan-3-0",
    **kwargs: Any,
) -> tuple[int, str, str, list[str]]:
    out, err = io.StringIO(), io.StringIO()
    sessions: list[str] = []

    def opener(session_id: str, _out_dir: Path) -> FakeSession:
        sessions.append(session_id)
        return session

    code = run_video_model(desk, target, opener=opener, out=out, err=err, **kwargs)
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
    assert session.reads == ["/v1/spines/story%201", VM_PATH]
    assert session.calls == [
        (VM_PATH, {"video_model": "wan_3_0", "preview": True}),
        (VM_PATH, {"video_model": "wan_3_0"}),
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


def test_without_a_target_it_prints_what_the_story_can_choose_and_sends_nothing(
    desk: Path,
) -> None:
    session = FakeSession()
    code, out, err, _ = _run(desk, session, None)
    assert (code, err, session.calls) == (0, "", [])
    assert "seedance_2_5: Seedance 2.5 - Richer." in out
    assert "happywan (current): HappyWan - Fast." in out
    assert "Uses about 4 times as many credits as HappyWan." in out
    assert "quality full_1080p: Full 1080p - Sharper. (Uses about 4 times" in out
    assert out.endswith("Applies to episodes you haven't filmed yet.\n")


def test_a_story_with_nothing_to_choose_says_so(desk: Path) -> None:
    only = {"models": [{"video_model": "happywan", "current": True, "qualities": []}]}
    code, out, _, _ = _run(desk, FakeSession(offer=(200, only)), None)
    assert (code, out) == (0, "There is nothing to choose for this story right now.\n")
    code, out, _, _ = _run(desk, FakeSession(offer=(200, {"models": []})), None)
    assert code == 0 and "nothing to choose" in out


def test_a_model_with_a_price_note_needs_a_yes_and_changes_nothing_without_it(
    desk: Path,
) -> None:
    session = FakeSession(preview=(200, {"video_lane": "x", "notice": ["Heads up."]}))
    code, out, err, _ = _run(desk, session, "seedance_2_5")
    assert code == 2
    assert out == "Heads up.\nUses about 4 times as many credits as HappyWan.\n"
    assert "--yes" in err
    assert session.calls == [
        (VM_PATH, {"video_model": "seedance_2_5", "preview": True})
    ]


def test_a_yes_changes_it_and_prints_toast_lane_and_quality(desk: Path) -> None:
    session = FakeSession(
        200,
        {
            "video_lane": "seedance-2.5",
            "video_quality": "standard",
            "toast": "Changed.",
        },
        preview=(200, {"video_lane": "x", "notice": ["Heads up."]}),
    )
    code, out, err, _ = _run(desk, session, "seedance-2-5", yes=True)
    assert (code, err) == (0, "")
    assert out == "Changed.\nVideo lane: seedance-2.5\nVideo quality: standard\n"
    assert session.calls[-1] == (VM_PATH, {"video_model": "seedance_2_5"})


def test_a_change_with_no_notice_and_no_price_is_made_at_once(desk: Path) -> None:
    session = FakeSession(200, {"video_lane": "wan-3.0"})
    code, _, _, _ = _run(desk, session, "wan_3_0")
    assert code == 0
    assert [c[1].get("preview") for c in session.calls] == [True, None]


def test_a_quality_alone_is_checked_against_the_current_model_and_sent_as_listed(
    desk: Path,
) -> None:
    session = FakeSession(
        200, {"video_lane": "happywan", "video_quality": "full_1080p"}
    )
    code, out, err, _ = _run(desk, session, None, quality="full-1080p")
    assert code == 2
    assert "Uses about 4 times the credits of Standard" in out
    assert session.calls == [
        (VM_PATH, {"video_quality": "full_1080p", "preview": True})
    ]
    code, out, _, _ = _run(desk, session, None, quality="full-1080p", yes=True)
    assert code == 0 and "Video quality: full_1080p" in out
    assert session.calls[-1] == (VM_PATH, {"video_quality": "full_1080p"})


def test_a_quality_the_model_does_not_list_is_refused_before_sending(
    desk: Path,
) -> None:
    session = FakeSession()
    code, _, err, _ = _run(desk, session, "seedance_2_5", quality="full_1080p")
    assert code == 2
    assert "not offered on seedance_2_5" in err and "Qualities you can use: none" in err
    assert session.calls == []


def test_a_model_the_story_cannot_choose_is_refused_before_sending(
    desk: Path,
) -> None:
    session = FakeSession()
    code, _, err, _ = _run(desk, session, "kling")
    assert code == 2
    assert "happywan, seedance_2_5, wan_3_0" in err
    assert session.calls == []


def test_a_refusal_on_the_preview_is_printed_in_the_servers_words(desk: Path) -> None:
    body = {"error": {"code": "busy_filming", "message": "A film is running."}}
    session = FakeSession(preview=(409, body))
    code, out, err, _ = _run(desk, session, "wan_3_0")
    assert (code, out) == (2, "")
    assert err == "HTTP 409: busy_filming: A film is running.\n"
    assert len(session.calls) == 1


def test_an_older_server_still_does_the_old_move(desk: Path) -> None:
    session = FakeSession(
        200, {"video_lane": "wan-3.0", "toast": "Moved"}, offer=(404, NO_ROUTE)
    )
    code, out, _, _ = _run(desk, session)
    assert (code, out) == (0, "Moved\nVideo lane: wan-3.0\n")
    assert session.calls == [(VM_PATH, {"video_model": "wan_3_0"})]


@pytest.mark.parametrize(
    ("target", "quality"),
    [(None, None), ("seedance_2_5", None), ("wan-3-0", "full_1080p")],
)
def test_an_older_server_says_plainly_it_does_not_offer_anything_new(
    desk: Path, target: str | None, quality: str | None
) -> None:
    session = FakeSession(offer=(405, NO_ROUTE))
    code, out, err, _ = _run(desk, session, target, quality=quality)
    assert (code, out) == (2, "")
    assert "doesn't offer" in err and "yet" in err
    assert session.calls == []


def test_a_404_that_names_a_missing_story_is_not_mistaken_for_an_older_server(
    desk: Path,
) -> None:
    body = {"error": {"code": "story_not_found", "message": "Not yours"}}
    code, _, err, _ = _run(desk, FakeSession(offer=(404, body)), None)
    assert code == 2 and err.endswith(NOT_OWNER_HINT + "\n")


def test_the_list_marks_the_quality_the_current_model_films_at(desk: Path) -> None:
    code, out, _, _ = _run(desk, FakeSession(offer=(200, KLING_OFFER)), None)
    assert code == 0
    assert (
        "  kling_4_5 (current): Kling 4.5 - Films each take from its own drawn pictures, "
        "and keeps your characters' saved voices.\n"
        "    quality standard: Standard - Filmed smaller, then sharpened to 1080p.\n"
        "    quality full_1080p (current): Full 1080p - Filmed at 1080p from the start, "
        "for the sharpest faces and details. (Uses about 4 times the credits of Standard)\n"
    ) in out
    assert "quality full_1080p (current)" not in out.split("kling_4_5")[0]


def test_asking_for_the_quality_the_story_already_films_at_needs_no_yes(
    desk: Path,
) -> None:
    session = FakeSession(
        200,
        {"video_lane": "kling-4.5", "video_quality": "full_1080p", "toast": "Same."},
        offer=(200, KLING_OFFER),
    )
    code, _, err, _ = _run(desk, session, None, quality="full_1080p")
    assert (code, err) == (0, "")
    assert session.calls[-1] == (VM_PATH, {"video_quality": "full_1080p"})
