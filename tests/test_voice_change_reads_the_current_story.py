"""``finish --voice NAME`` and ``revoice --cast NAME`` find the person in the server's story, not the desk's copy."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import SPINE
from test_kit_cut_and_blur_on_server import Server, install_stand_in

from creation.cli_produce import main
from creation.post import desk as post_desk_module

COMMANDS = [("finish", "--voice"), ("revoice", "--cast")]


@pytest.fixture
def server(post_desk: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    return install_stand_in(monkeypatch)


def _story_now(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[], dict[str, Any]]
) -> None:
    run = SimpleNamespace(
        spine=lambda _id: answer(), client=SimpleNamespace(close=lambda: None)
    )
    monkeypatch.setattr(post_desk_module, "open_api", lambda *_a, **_k: run)


def _with_second_aya() -> dict[str, Any]:
    story = json.loads(json.dumps(SPINE))
    story["cast"].append(
        {"cast_id": "cast_aya-2", "name": "Aya", "role": "The new twin"}
    )
    return story


def _change(desk: Path, command: tuple[str, str], who: str) -> int:
    name, flag = command
    return main([name, "--desk", str(desk), "--episode", "1", "--take", "t2", flag, who, "--yes"])  # fmt: skip


@pytest.mark.parametrize("command", COMMANDS, ids=[c for c, _ in COMMANDS])
def test_a_newer_character_with_the_same_name_makes_it_ask(
    command: tuple[str, str],
    post_desk: Path,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _story_now(monkeypatch, _with_second_aya)

    assert _change(post_desk, command, "Aya") == 2
    assert server.requests == []
    said = capsys.readouterr().err
    assert "Which one do you mean" in said and "cast_aya-2" in said

    assert _change(post_desk, command, "cast_aya-2") == 0
    assert [body["cast_id"] for _, body in server.sent()] == ["cast_aya-2"]


def _refused() -> dict[str, Any]:
    raise SystemExit("HTTP 503 GET /v1/spines/spine_test: busy")


def _dropped() -> dict[str, Any]:
    raise httpx.ConnectError("no route to host")


@pytest.mark.parametrize("command", COMMANDS, ids=[c for c, _ in COMMANDS])
@pytest.mark.parametrize("unreadable", [_refused, _dropped, dict])
def test_a_story_that_cannot_be_read_stops_and_sends_nothing(
    unreadable: Callable[[], dict[str, Any]],
    command: tuple[str, str],
    post_desk: Path,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _story_now(monkeypatch, unreadable)

    assert _change(post_desk, command, "Aya") == 2
    assert server.requests == []
    assert "could not be read" in capsys.readouterr().err
