"""The server's API description is read once per run, within a total deadline."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from creation.harness import session as session_module
from creation.harness.session import DramaApiRunSession

DOC = b'{"components": {"schemas": {}}}'


def _session(tmp_path: Path, handler: httpx.MockTransport) -> DramaApiRunSession:
    run = DramaApiRunSession(
        base_url="https://drama.example", token="t", out_dir=tmp_path
    )
    run.client = httpx.Client(transport=handler)
    return run


def test_the_description_is_downloaded_once_per_run(tmp_path: Path) -> None:
    reads: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        reads.append(request.url.path)
        return httpx.Response(200, content=DOC)

    run = _session(tmp_path, httpx.MockTransport(answer))

    assert run.get_optional("/openapi.json") == (200, {"components": {"schemas": {}}})
    assert run.get_optional("/openapi.json") == (200, {"components": {"schemas": {}}})
    assert reads == ["/openapi.json"]


def test_a_trickling_description_reads_as_unknown_at_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_module, "OPENAPI_DEADLINE_SECONDS", 0.2)

    class Trickle(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for _ in range(50):
                time.sleep(0.05)
                yield b" "

    run = _session(
        tmp_path, httpx.MockTransport(lambda _r: httpx.Response(200, stream=Trickle()))
    )

    started = time.monotonic()
    assert run.get_optional("/openapi.json") == (0, None)
    assert time.monotonic() - started < 2.0


def test_a_dropped_connection_reads_as_unknown_without_retrying(tmp_path: Path) -> None:
    tries: list[int] = []

    def drop(request: httpx.Request) -> httpx.Response:
        tries.append(1)
        raise httpx.RemoteProtocolError("server went away", request=request)

    run = _session(tmp_path, httpx.MockTransport(drop))

    assert run.get_optional("/openapi.json") == (0, None)
    assert tries == [1]


def test_other_reads_are_not_cached(tmp_path: Path) -> None:
    reads: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        reads.append(request.url.path)
        return httpx.Response(200, json={"ok": True})

    run = _session(tmp_path, httpx.MockTransport(answer))

    run.get_optional("/v1/spines/s")
    run.get_optional("/v1/spines/s")
    assert reads == ["/v1/spines/s", "/v1/spines/s"]
