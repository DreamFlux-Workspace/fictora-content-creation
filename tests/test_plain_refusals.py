from __future__ import annotations

from pathlib import Path

import pytest
from test_kit_cut_and_blur_on_server import (
    POST_EDIT,
    Server,
    install_stand_in,
)

from creation.cli_produce import main

DIRECTOR_CUT = "This episode plays a Director cut, which doesn't show take edits yet. Film the take again to change it."
DIRECTOR_CUT_TAKE_EDITS = (
    "This episode plays a Director cut, which shows a take's sound edits but not its picture edits. "
    "Film the take again to change the picture."
)
JAPANESE = "この話はディレクターズカットで流れるため、テイクの編集はまだ反映されません。変えるにはテイクを撮り直してください。"


@pytest.fixture
def server(post_desk: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    return install_stand_in(monkeypatch)


def _take_edit(desk: Path, command: str, *settings: str) -> int:
    return main(
        [command, "--desk", str(desk), "--episode", "1", "--take", "t2", *settings]
    )


@pytest.mark.parametrize(
    "settings",
    [
        ("--mute", "1-2"),
        ("--mute", "1-2", "--preview"),
    ],
)
def test_a_director_cut_status_does_not_stop_a_sound_edit(
    settings: tuple[str, ...], post_desk: Path, server: Server
) -> None:
    server.status_body = {
        "status": "completed",
        "take_edits_unavailable": DIRECTOR_CUT_TAKE_EDITS,
    }

    code = main(
        [
            "finish",
            "--desk",
            str(post_desk),
            "--episode",
            "1",
            "--take",
            "t2",
            *settings,
        ]
    )

    assert code == 0
    assert [request.url.path for request in server.requests][-1].startswith(POST_EDIT)


@pytest.mark.parametrize("sentence", [DIRECTOR_CUT, JAPANESE])
def test_a_409_on_the_edit_is_the_servers_sentence_not_an_error(
    sentence: str,
    post_desk: Path,
    server: Server,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server.refusal = (
        409,
        {"error": {"code": "take_post_edit_unavailable", "message": sentence}},
    )

    assert _take_edit(post_desk, "freeze", "--at", "1.5", "--hold", "0.6") == 2

    err = capsys.readouterr().err
    assert err == f"Stopped: {sentence}\n"
    assert "Traceback" not in err
