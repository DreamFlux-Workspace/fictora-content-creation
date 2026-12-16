"""``music-feeling`` shows the server's four music options in its order and sends the picked one back."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fake_api import FakeApi

from creation.cli_produce import main
from creation.harness.http_util import CLIENT_CAPABILITIES_HEADER, api_headers

ROUTE = "/v1/spines/sp1/episodes/episode_01/music-feeling"


def _view(version: str = "v1", answer: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "spine_id": "sp1", "spine_version": version, "episode_id": "episode_01",
        "line": "What should the music feel like?",
        "options": [
            {"kind": "suggested", "index": 0, "label": "Cold and tense", "description": "Low strings under the stand-off."},
            {"kind": "suggested", "index": 1, "label": "Quietly sad", "description": "A lone piano as she leaves."},
            {"kind": "no_music", "index": None, "label": "No music", "description": None},
            {"kind": "own_words", "index": None, "label": "Something else…", "description": None},
        ],
        "answer": answer, "answerable": True,
    }  # fmt: skip


def _posts(api: FakeApi) -> list[dict[str, Any]]:
    return [body or {} for m, p, body, _ in api.calls if m == "POST" and p == ROUTE]


def _run(desk: Path, *extra: str) -> int:
    return main(["music-feeling", "--desk", str(desk), "--episode", "1", *extra])


def test_no_answer_prints_the_four_options_in_the_servers_order_and_sends_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view()

    assert _run(desk) == 0

    assert _posts(api) == []
    lines = capsys.readouterr().out.splitlines()
    assert lines[:6] == [
        "Music for episode 1: What should the music feel like?",
        "  1. Cold and tense: Low strings under the stand-off.",
        "  2. Quietly sad: A lone piano as she leaves.",
        "  3. No music",
        "  4. Something else…",
        "Answer: not answered yet, so the server picks the music it uses for this show.",
    ]
    assert lines[6].endswith('4 "your own words".')


@pytest.mark.parametrize(
    ("args", "answer"),
    [
        (("1",), {"kind": "suggested", "index": 0}),
        (("2",), {"kind": "suggested", "index": 1}),
        (("3",), {"kind": "no_music"}),
        (
            ("4", "  warm and hopeful "),
            {"kind": "own_words", "text": "warm and hopeful"},
        ),
    ],
)
def test_each_answer_sends_its_kind_against_the_version_it_read(
    desk: Path, api: FakeApi, args: tuple[str, ...], answer: dict[str, Any]
) -> None:
    api.routes[("GET", ROUTE)] = _view()
    api.routes[("POST", ROUTE)] = (200, _view(answer=answer))

    assert _run(desk, *args) == 0

    assert _posts(api) == [{"spine_version": "v1", "answer": answer}]


def test_the_saved_answer_is_shown_in_the_servers_words(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view(answer={"kind": "own_words", "text": "warm"})

    assert _run(desk) == 0

    assert 'Answer: Something else… "warm".' in capsys.readouterr().out


def test_new_music_with_no_feeling_reads_as_the_servers_pick(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view(answer={"kind": "server_pick"})

    assert _run(desk) == 0

    assert "Answer: music, in a feeling the server picks" in capsys.readouterr().out


def test_own_words_without_words_sends_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view()

    assert _run(desk, "4") == 2

    assert _posts(api) == []
    assert "4 needs the words too" in capsys.readouterr().out


def test_a_stale_version_reads_the_question_again_and_retries_once(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    reads = iter([_view("v1"), _view("v2")])
    api.routes[("GET", ROUTE)] = lambda *_: next(reads)
    answers = iter(
        [
            (409, {"error": {"code": "spine_version_conflict"}}),
            (200, _view("v3", answer={"kind": "no_music"})),
        ]
    )
    api.routes[("POST", ROUTE)] = lambda *_: next(answers)

    assert _run(desk, "3") == 0

    assert [body["spine_version"] for body in _posts(api)] == ["v1", "v2"]
    assert "Answer: No music." in capsys.readouterr().out


def test_a_second_conflict_is_not_retried_again(desk: Path, api: FakeApi) -> None:
    api.routes[("GET", ROUTE)] = _view()
    api.routes[("POST", ROUTE)] = (409, {"error": {"code": "spine_version_conflict"}})

    assert _run(desk, "1") == 2

    assert len(_posts(api)) == 2


def test_a_finished_episode_says_its_music_cannot_change(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view()
    api.routes[("POST", ROUTE)] = (
        409,
        {"error": {"code": "music_feeling_episode_finished"}},
    )

    assert _run(desk, "2") == 2

    assert "is finished, so its music can't change now" in capsys.readouterr().out


def test_an_older_server_is_skipped_quietly(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(desk, "1") == 0

    assert _posts(api) == []
    assert "doesn't ask about music yet" in capsys.readouterr().out


def _hw_view(
    version: str = "v1", answer: dict[str, Any] | None = None, answerable: bool = True
) -> dict[str, Any]:
    view = _view(version, answer)
    view["options"] = [
        {"kind": "native", "label": "Its own music", "description": "Made by the video model inside each take"},
        *view["options"][:2],
        {"kind": "no_music", "label": "No music"},
        {"kind": "own_words", "label": "Something else…"},
    ]  # fmt: skip
    view["answerable"] = answerable
    return view


def test_the_kit_announces_the_video_model_music_capability_on_every_call() -> None:
    sent = api_headers("t", "s")[CLIENT_CAPABILITIES_HEADER].split(",")

    assert "video-model-music-1" in sent
    assert "pitch-card-1" in sent


def test_five_options_are_numbered_in_the_servers_order(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _hw_view(answer={"kind": "native"})

    assert _run(desk) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[1:7] == [
        "  1. Its own music: Made by the video model inside each take",
        "  2. Cold and tense: Low strings under the stand-off.",
        "  3. Quietly sad: A lone piano as she leaves.",
        "  4. No music",
        "  5. Something else…",
        "Answer: Its own music.",
    ]
    assert "1|2|3|4, or" in lines[7]
    assert lines[7].endswith('5 "your own words".')
    assert _posts(api) == []


@pytest.mark.parametrize(
    ("args", "answer"),
    [
        (("1",), {"kind": "native"}),
        (("2",), {"kind": "suggested", "index": 0}),
        (("3",), {"kind": "suggested", "index": 1}),
        (("4",), {"kind": "no_music"}),
        (("5", " calm "), {"kind": "own_words", "text": "calm"}),
    ],
)
def test_each_of_five_answers_sends_its_kind(
    desk: Path, api: FakeApi, args: tuple[str, ...], answer: dict[str, Any]
) -> None:
    api.routes[("GET", ROUTE)] = _hw_view()
    api.routes[("POST", ROUTE)] = (200, _hw_view(answer=answer))

    assert _run(desk, *args) == 0

    assert _posts(api) == [{"spine_version": "v1", "answer": answer}]


def test_a_number_outside_the_list_is_refused_plainly(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view()

    assert _run(desk, "5") == 2

    assert _posts(api) == []
    assert "pick 1 to 4" in capsys.readouterr().out


def test_four_options_still_number_one_to_four_with_own_words_last(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view()

    assert _run(desk) == 0

    out = capsys.readouterr().out
    assert "  4. Something else…" in out
    assert "5." not in out
    assert "music-feeling --desk" in out
    assert "1|2|3, or" in out


def test_an_answer_that_is_not_answerable_prints_decided_and_sends_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _hw_view(answer={"kind": "native"}, answerable=False)

    assert _run(desk) == 0
    shown = capsys.readouterr().out
    assert "The music for this episode is already decided." in shown
    assert "To answer" not in shown

    assert _run(desk, "4") == 2
    assert "already decided" in capsys.readouterr().out
    assert _posts(api) == []


def test_a_locked_answer_from_the_server_says_it_is_decided(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _hw_view()
    api.routes[("POST", ROUTE)] = (409, {"error": {"code": "film_ask_locked"}})

    assert _run(desk, "4") == 2

    assert len(_posts(api)) == 1
    assert "The music for this episode is already decided." in capsys.readouterr().out


def _reordered_view(version: str) -> dict[str, Any]:
    view = _view(version)
    view["options"] = [view["options"][3], view["options"][2], *view["options"][:2]]
    return view


def test_a_conflict_resends_the_same_kind_even_when_the_list_was_reordered(
    desk: Path, api: FakeApi
) -> None:
    reads = iter([_view("v1"), _reordered_view("v2")])
    api.routes[("GET", ROUTE)] = lambda *_: next(reads)
    answers = iter(
        [
            (409, {"error": {"code": "spine_version_conflict"}}),
            (200, _view("v3", answer={"kind": "suggested", "index": 1})),
        ]
    )
    api.routes[("POST", ROUTE)] = lambda *_: next(answers)

    assert _run(desk, "2") == 0

    assert [b["answer"] for b in _posts(api)] == [
        {"kind": "suggested", "index": 1},
        {"kind": "suggested", "index": 1},
    ]


def test_a_conflict_with_the_picked_kind_gone_sends_nothing_more(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = _view("v2")
    gone["options"] = [o for o in gone["options"] if o["kind"] != "no_music"]
    reads = iter([_view("v1"), gone])
    api.routes[("GET", ROUTE)] = lambda *_: next(reads)
    api.routes[("POST", ROUTE)] = (409, {"error": {"code": "spine_version_conflict"}})

    assert _run(desk, "3") == 2

    assert len(_posts(api)) == 1
    assert "no longer offered" in capsys.readouterr().out


def test_a_list_without_own_words_describes_no_option_as_taking_words(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    view = _view()
    view["options"] = view["options"][:3]
    api.routes[("GET", ROUTE)] = view

    assert _run(desk) == 0
    shown = capsys.readouterr().out
    assert "1|2|3." in shown
    assert "your own words" not in shown

    assert _run(desk, "1", "some words") == 2
    assert "no option that takes your own words" in capsys.readouterr().out
    assert _posts(api) == []


def test_own_words_survive_a_conflict_and_a_reordered_list(
    desk: Path, api: FakeApi
) -> None:
    reads = iter([_view("v1"), _reordered_view("v2")])
    api.routes[("GET", ROUTE)] = lambda *_: next(reads)
    answers = iter(
        [
            (409, {"error": {"code": "spine_version_conflict"}}),
            (200, _view("v3", answer={"kind": "own_words", "text": "calm"})),
        ]
    )
    api.routes[("POST", ROUTE)] = lambda *_: next(answers)

    assert _run(desk, "4", "calm") == 0

    assert [b["answer"] for b in _posts(api)] == [
        {"kind": "own_words", "text": "calm"}
    ] * 2
    assert [b["spine_version"] for b in _posts(api)] == ["v1", "v2"]


def test_few_cues_sends_the_answer_with_cue_density_few(
    desk: Path, api: FakeApi
) -> None:
    api.routes[("GET", ROUTE)] = _view()
    api.routes[("POST", ROUTE)] = (
        200,
        _view(answer={"kind": "own_words", "text": "eerie"}),
    )

    assert _run(desk, "4", "eerie", "--few-cues") == 0

    assert _posts(api) == [
        {
            "spine_version": "v1",
            "answer": {"kind": "own_words", "text": "eerie"},
            "cue_density": "few",
        }
    ]


def test_few_cues_on_a_server_without_it_says_so_and_saves_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    api.routes[("GET", ROUTE)] = _view()
    api.routes[("POST", ROUTE)] = (
        422,
        {"detail": [{"type": "extra_forbidden", "loc": ["body", "cue_density"]}]},
    )

    assert _run(desk, "1", "--few-cues") == 2

    assert "can't play music as a few cues yet" in capsys.readouterr().out


def test_few_cues_without_an_answer_sends_nothing(desk: Path, api: FakeApi) -> None:
    api.routes[("GET", ROUTE)] = _view()

    assert _run(desk, "--few-cues") == 2

    assert _posts(api) == []
