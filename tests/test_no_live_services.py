"""The test run itself cannot reach Railway or any live service (``no_live_services``)."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

import no_live_services as guard
from creation.harness import credentials

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX stand-ins")


@pytest.fixture
def stopped() -> Iterator[list[str]]:
    """For tests that walk into the guard on purpose: hand them the record, then clear it."""

    yield guard.blocked
    guard.blocked.clear()


@pytest.fixture
def stand_in_railway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ``railway`` first on ``PATH`` that only leaves a file behind; return that file."""

    called = tmp_path / "railway-was-called"
    program = tmp_path / "bin" / "railway"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\n: > '{called}'\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    return called


def test_the_kits_railway_fallback_does_not_start_the_program(
    tmp_path: Path, stand_in_railway: Path, stopped: list[str]
) -> None:
    cause = r"start the `railway` program \(from creation/harness/credentials\.py:\d+\)"
    with pytest.raises(guard.LiveServiceBlocked, match=cause):
        credentials.load_drama_api_credentials(tmp_path)

    assert not stand_in_railway.exists()


@pytest.mark.parametrize("how", ["absolute path", "through a shell", "shell=True"])
def test_railway_is_stopped_however_it_is_named(
    how: str, stand_in_railway: Path, stopped: list[str]
) -> None:
    program = str(stand_in_railway.parent / "bin" / "railway")
    command = {
        "absolute path": [program, "variables"],
        "through a shell": ["sh", "-c", f"{program} variables"],
        "shell=True": f"cd / && '{program}' variables",
    }[how]

    with pytest.raises(guard.LiveServiceBlocked):
        subprocess.run(command, shell=how == "shell=True", check=False)

    assert not stand_in_railway.exists()


def test_a_child_process_finds_the_stand_in_first() -> None:
    assert shutil.which("railway") == str(guard.SHIMS / "railway")


@pytest.mark.parametrize(
    "url", ["https://drama.example.invalid", "http://203.0.113.1/v1"]
)
def test_a_connection_off_this_machine_is_refused(url: str, stopped: list[str]) -> None:
    with pytest.raises(guard.LiveServiceBlocked, match="connect to"):
        httpx.get(url)


def test_a_swallowed_refusal_is_still_on_the_record(stopped: list[str]) -> None:
    try:
        httpx.get("https://drama.example.invalid")
    except Exception:
        pass

    assert len(stopped) == 1 and "Tests never reach live services" in stopped[0]


def test_ffmpeg_is_not_given_a_web_address(stopped: list[str]) -> None:
    with pytest.raises(guard.LiveServiceBlocked, match="fetch"):
        subprocess.run(["ffmpeg", "-i", "https://media.example/a.mp4"], check=False)


def test_this_machine_stays_reachable() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(("localhost", server.getsockname()[1])):
            pass


def test_keys_addresses_and_proxies_are_taken_out_of_the_environment() -> None:
    environ = {
        "FICTORA_DRAMA_GENERATION_SERVICE_TOKEN": "t",
        "FICTORA_DRAMA_GENERATION_API_BASE_URL": "u",
        "RAILWAY_PROJECT_ID": "p",
        "FAL_KEY": "k",
        "https_proxy": "x",
        "HOME": "/h",
    }

    guard.scrub_environment(environ)

    assert environ == {"HOME": "/h", "GIT_ALLOW_PROTOCOL": "file"}


def test_the_kits_own_env_file_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("FICTORA_DRAMA_GENERATION_SERVICE_TOKEN=real\n")
    monkeypatch.setattr(guard, "REPO_ENV", env_file.resolve())

    assert credentials.env_drama_api_credentials(env_file)[1] == ""
