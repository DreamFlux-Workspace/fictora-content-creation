"""A script read is written from a video's captions and replay data, and every claim in it is held to them."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
import scripts.youtube_trope_teardown as teardown


def _captions(*events: tuple[int, str]) -> dict[str, Any]:
    return {
        "events": [{"tStartMs": ms, "segs": [{"utf8": text}]} for ms, text in events]
    }


def _heat(
    duration: int, values: dict[int, float], buckets: int = 100
) -> list[dict[str, float]]:
    size = duration / buckets
    return [
        {
            "start_time": i * size,
            "end_time": (i + 1) * size,
            "value": values.get(i, 0.1),
        }
        for i in range(buckets)
    ]


def _row(video_id: str = "vid", **overrides: str) -> dict[str, str]:
    base = {
        "market": "jp",
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": "【漫画】t",
        "title_meaning": "meaning",
        "trope": "exiled healer",
        "copyable": "yes",
        "views_per_month": "1000",
        "duration_s": "1000",
    }
    return {**base, **overrides}


def _source(**info: Any) -> dict[str, Any]:
    captions = _captions(
        (400, "古いんだよ。"),
        (20_000, "承知しました。"),
        (500_000, "全部切り替えます。"),
        (990_000, "ありがとうございました。"),
    )
    return teardown.build_source(
        _row(),
        {"duration": 1000, "heatmap": _heat(1000, {50: 1.0}), **info},
        captions,
        "auto",
    )


def _read(**overrides: Any) -> dict[str, Any]:
    base = {
        "video_id": "vid",
        "opening_line": {"at_s": 0, "native": "古いんだよ", "meaning": "That is old."},
        "hook_type": "insult-or-threat",
        "premise_clear_by_s": 20,
        "unfair_moment_s": 0,
        "turn_s": 500,
        "beats": [
            {"at_s": 0, "beat": "the insult"},
            {"at_s": 20, "beat": "the quiet yes"},
            {"at_s": 500, "beat": "the switch"},
            {"at_s": 990, "beat": "the thanks"},
        ],
        "peak_lines": [
            {
                "start_s": 500,
                "native": "全部 切り替えます",
                "meaning": "We switch it all.",
                "what_happens": "the turn",
            }
        ],
        "voice": "dialogue",
        "trope_fits": "yes",
        "existing_work_named": "",
    }
    return {**base, **overrides}


def test_captions_become_timed_lines_of_a_few_seconds() -> None:
    lines = teardown.parse_json3(
        _captions((400, "a"), (3_000, "b"), (3_500, "\n"), (9_000, "c"), (20_000, "d"))
    )

    assert lines == [
        {"t": 0, "text": "a b"},
        {"t": 9, "text": "c"},
        {"t": 20, "text": "d"},
    ]


def test_replay_peaks_leave_out_the_opening_the_weak_and_the_neighbours() -> None:
    heat = _heat(1000, {0: 1.0, 40: 0.9, 41: 0.8, 60: 0.6, 80: 0.2})

    peaks = teardown.find_peaks(heat, 1000)

    assert [(p["start_s"], p["replay"], p["at_pct"]) for p in peaks] == [
        (400, 0.9, 40),
        (600, 0.6, 60),
    ]


def test_a_read_may_speak_about_the_opening_the_peaks_and_the_ending() -> None:
    windows = teardown.plan_windows(5000, [{"start_s": 2000, "end_s": 2050}])

    assert [(w["from_s"], w["to_s"], w["why"]) for w in windows] == [
        (0, 600, ["opening"]),
        (1955, 2095, ["replay peak"]),
        (4880, 5000, ["ending"]),
    ]


def test_a_short_video_is_one_window() -> None:
    windows = teardown.plan_windows(500, [{"start_s": 300, "end_s": 305}])

    assert [(w["from_s"], w["to_s"]) for w in windows] == [(0, 500)]


def test_the_source_keeps_only_the_lines_inside_its_windows_and_counts_the_speech() -> (
    None
):
    captions = _captions((0, "あいう"), (3_000_000, "えお"), (4_990_000, "かき"))

    source = teardown.build_source(
        _row(),
        {
            "duration": 5000,
            "heatmap": [],
            "chapters": [{"start_time": 0.0, "title": "一"}],
        },
        captions,
        "auto",
    )

    assert [line["text"] for line in source["lines"]] == ["あいう", "かき"]
    assert source["chars_per_minute"] == round(7 / (5000 / 60))
    assert source["chapters"] == [{"start_s": 0, "title": "一"}]
    assert (source["video_id"], source["trope"], source["caption_source"]) == (
        "vid",
        "exiled healer",
        "auto",
    )


def test_a_read_that_follows_the_transcript_is_valid() -> None:
    assert teardown.check_read(_source(), _read()) == []


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"video_id": "other"}, "video_id must be vid"),
        (
            {"opening_line": {"at_s": 0, "native": "新しいんだよ", "meaning": "m"}},
            "opening_line: the native line is not in the transcript",
        ),
        (
            {
                "opening_line": {
                    "at_s": 500,
                    "native": "全部切り替えます",
                    "meaning": "m",
                }
            },
            "opening_line.at_s must be a second within the first 60",
        ),
        ({"hook_type": "banger"}, "hook_type 'banger' is not one of"),
        ({"voice": "loud"}, "voice 'loud' is not one of"),
        (
            {"premise_clear_by_s": 5000},
            "premise_clear_by_s must be a second inside the video",
        ),
        ({"unfair_moment_s": 600, "turn_s": 500}, "unfair_moment_s comes after turn_s"),
        ({"beats": [{"at_s": 0, "beat": "one"}]}, "beats must be 4 to 8 objects"),
        (
            {"beats": [{"at_s": t, "beat": "b"} for t in (0, 500, 20, 990)]},
            "beats must be in time order",
        ),
        (
            {"beats": [{"at_s": t, "beat": "b"} for t in (0, 20, 700, 990)]},
            "beat at 700 s is outside the excerpt",
        ),
        ({"peak_lines": []}, "peak at 500 s has no peak_lines entry"),
        (
            {
                "peak_lines": [
                    {
                        "start_s": 500,
                        "native": "嘘です",
                        "meaning": "m",
                        "what_happens": "w",
                    }
                ]
            },
            "peak_lines at 500 s: the native line is not in the transcript",
        ),
        ({"trope_fits": "no"}, "trope_note must say why"),
    ],
)
def test_a_read_is_held_to_its_video(overrides: dict[str, Any], error: str) -> None:
    errors = teardown.check_read(_source(), _read(**overrides))

    assert any(error in e for e in errors), errors


def test_a_turn_the_excerpt_does_not_show_is_null_not_a_guess() -> None:
    assert (
        teardown.check_read(_source(), _read(unfair_moment_s=None, turn_s=None)) == []
    )


def _write_videos(out: Path, rows: list[dict[str, str]]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (out / "videos.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_fetch_reads_the_top_copyable_videos_of_each_trope_once(tmp_path: Path) -> None:
    _write_videos(
        tmp_path,
        [
            _row("low", views_per_month="10"),
            _row("top", views_per_month="900"),
            _row("mid", views_per_month="500"),
            _row("held", views_per_month="9999", copyable="unclear"),
            _row("silent", trope="kind stew"),
        ],
    )
    asked = []

    def download(url: str, language: str) -> Any:
        asked.append((url[-3:], language))
        if url.endswith("silent"):
            return None
        return {"duration": 1000, "heatmap": []}, _captions((0, "はい")), "auto"

    first = teardown.fetch(tmp_path, per_trope=2, download=download)
    second = teardown.fetch(tmp_path, per_trope=2, download=download)

    assert first == {
        "fetched": 2,
        "cached": 0,
        "no_captions": ["silent"],
        "batches": [{"batch": "jp_01", "videos": ["top", "mid"]}],
    }
    assert (second["fetched"], second["cached"]) == (0, 2)
    assert [a for a in asked if a[0] != "ent"] == [("top", "ja"), ("mid", "ja")]


def test_collect_keeps_the_valid_reads_and_names_the_rest(tmp_path: Path) -> None:
    target = tmp_path / "judging" / "teardown"
    target.mkdir(parents=True)
    for video_id in ("vid", "bad", "unread"):
        source = {**_source(), "video_id": video_id}
        (target / f"{video_id}.json").write_text(json.dumps(source), encoding="utf-8")
    (target / "vid.read.json").write_text(json.dumps(_read()), encoding="utf-8")
    (target / "bad.read.json").write_text(
        json.dumps(_read(video_id="bad", voice="loud")), encoding="utf-8"
    )

    summary = teardown.collect(tmp_path)

    collected = json.loads(
        (tmp_path / "judging" / "teardown.json").read_text(encoding="utf-8")
    )
    assert summary["script_reads"] == 1
    assert sorted(summary["left_out"]) == ["bad", "unread"]
    assert [
        (v["video_id"], v["hook_type"], v["peaks"][0]["start_s"])
        for v in collected["videos"]
    ] == [("vid", "insult-or-threat", 500)]


def test_validate_names_the_file_and_every_problem(tmp_path: Path) -> None:
    target = tmp_path / "judging" / "teardown"
    target.mkdir(parents=True)
    (target / "vid.json").write_text(json.dumps(_source()), encoding="utf-8")
    (target / "vid.read.json").write_text(
        json.dumps(_read(voice="loud")), encoding="utf-8"
    )

    with pytest.raises(
        SystemExit, match=r"vid\.read\.json is invalid:\n  voice 'loud'"
    ):
        teardown.main(["validate", "--out", str(tmp_path), "--video", "vid"])
