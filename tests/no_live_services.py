"""No test can reach Railway or any other live service. ``conftest`` installs this for every run.

Three doors are shut: starting a program that talks to a live service, opening a connection to
anything but this machine, and reading keys or server addresses from the environment or the
kit's ``.env``. What a test hits there raises :class:`LiveServiceBlocked` and also fails the
test at its end, so a caller that swallows the error cannot hide it.
"""

from __future__ import annotations

import ipaddress
import os
import shlex
import socket
import subprocess
import traceback
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

from creation import setup_check
from creation.harness import credentials

#: Programs whose only job here would be to talk to a live service.
LIVE_PROGRAMS = frozenset({"railway", "yt-dlp", "curl", "wget"})
#: Programs that run whatever program their words name.
_LAUNCHERS = frozenset({"sh", "bash", "zsh", "env", "cmd"})
#: Local tools that will also fetch a web address given to them.
_FETCHES_URLS = frozenset({"ffmpeg", "ffprobe"})
#: Stand-in programs first on ``PATH``, for the child processes this module cannot patch.
SHIMS = Path(__file__).resolve().parent / "blocked_programs"
REPO_ENV = Path(__file__).resolve().parents[1] / ".env"
KIT = REPO_ENV.parent / "creation"

_SECRET_PREFIXES = ("FICTORA_", "RAILWAY_", "DRAMA_")
_SECRET_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_URL", "_ENDPOINT")

#: What the running test was stopped from doing.
blocked: list[str] = []


class LiveServiceBlocked(RuntimeError):
    """A test tried to reach a live service."""


def _block(what: str) -> None:
    ours = [
        f for f in traceback.extract_stack() if Path(f.filename).is_relative_to(KIT)
    ]
    if ours:
        where = Path(ours[-1].filename).relative_to(KIT.parent).as_posix()
        what = f"{what} (from {where}:{ours[-1].lineno})"
    sentence = (
        f"Tests never reach live services, and this one tried to {what}; "
        "give it a stand-in (the `api` fixture, a fake client or a fake program)."
    )
    blocked.append(sentence)
    raise LiveServiceBlocked(sentence)


def _is_this_machine(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in (None, "", "localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _program(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(suffix)
    return name


def _check_command(args: Any, shell: bool, executable: Any) -> None:
    if isinstance(args, (str, bytes, os.PathLike)):
        line = os.fsdecode(args)
        words = shlex.split(line) if shell else [line]
    else:
        words = [os.fsdecode(word) for word in args]
    if not words:
        return
    first = _program(os.fsdecode(executable or words[0]))
    started = [first]
    if shell or first in _LAUNCHERS:
        started += [_program(part) for word in words for part in word.split()]
    for name in started:
        if name in LIVE_PROGRAMS:
            _block(f"start the `{name}` program")
    if first in _FETCHES_URLS:
        for word in words:
            scheme, separator, rest = word.partition("://")
            host = rest.split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0]
            if separator and scheme in ("http", "https") and not _is_this_machine(host):
                _block(f"have `{first}` fetch {word}")


def scrub_environment(environ: MutableMapping[str, str]) -> None:
    """Take keys, server addresses and proxies out of ``environ``; shut git's network transports."""

    for name in list(environ):
        upper = name.upper()
        if (
            upper.startswith(_SECRET_PREFIXES)
            or upper.endswith(_SECRET_SUFFIXES)
            or upper.endswith("_PROXY")
        ):
            del environ[name]
    environ["GIT_ALLOW_PROTOCOL"] = "file"


def install() -> None:
    """Shut the three doors for the rest of this process."""

    real_popen = subprocess.Popen.__init__
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_load_env_file = credentials.load_env_file

    def popen(self: Any, args: Any, *rest: Any, **kwargs: Any) -> None:
        _check_command(args, bool(kwargs.get("shell")), kwargs.get("executable"))
        real_popen(self, args, *rest, **kwargs)

    def check_address(sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            if not _is_this_machine(address[0]):
                _block(f"connect to {address[0]}")

    def connect(self: socket.socket, address: Any) -> None:
        check_address(self, address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check_address(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *rest: Any, **kwargs: Any) -> Any:
        if not _is_this_machine(host):
            _block(f"connect to {host}")
        return real_getaddrinfo(host, *rest, **kwargs)

    def load_env_file(path: Path) -> None:
        if Path(path).resolve() != REPO_ENV:
            real_load_env_file(path)

    subprocess.Popen.__init__ = popen  # type: ignore[method-assign]
    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
    socket.getaddrinfo = getaddrinfo
    credentials.load_env_file = load_env_file
    setup_check.load_env_file = load_env_file
    scrub_environment(os.environ)
    os.environ["PATH"] = f"{SHIMS}{os.pathsep}{os.environ.get('PATH', '')}"
