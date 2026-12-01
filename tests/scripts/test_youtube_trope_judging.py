"""The judgment pass is cut into batches, each judged batch is held to the rubric, and only checked originals merge."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
import scripts.youtube_native_traction as ynt
import scripts.youtube_trope_judging as judging

VOCABULARY = {
    "exiled healer": "thrown out, then proven right",
    "kind stew": "kindness repaid",
}


def _row(market: str, video_id: str, title: str = "t") -> dict[str, str]:
    return {
        "market": market,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": title,
        "channel": "c",
        "subscribers": "100",
        "duration_s": "600",
        "views_per_month": "1000",
        "tags": "",
    }


def _judgment(video_id: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "video_id": video_id,
        "title_meaning": "meaning",
        "look": "anime",
        "based_on": "original",
        "trope": "exiled healer",
        "copyable": "yes",
    }
    return {**base, **overrides}


def _write_run(
    out: Path, rows: list[dict[str, str]], size: int = 2
) -> list[judging.Batch]:
    target = out / "judging"
    target.mkdir(parents=True)
    with (out / "videos.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    batches = judging.plan_batches(rows, top=50, size=size)
    for b in batches:
        payload = {
            "batch": b.batch_id,
            "market": b.market,
            "sheet": "x.jpg",
            "videos": b.videos,
        }
        (target / f"batch_{b.batch_id}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
    return batches


def _write_judged(out: Path, batch_id: str, judgments: list[dict[str, Any]]) -> None:
    path = out / "judging" / f"batch_{batch_id}.judged.json"
    path.write_text(json.dumps({"judgments": judgments}), encoding="utf-8")


def _write_cached_video(
    out: Path, video_id: str, description: str, tags: list[str] | None = None
) -> None:
    """The record the traction scan caches for each video it enriched."""
    path = out / "raw" / "videos" / f"{video_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"id": video_id, "description": description, "tags": tags or []}),
        encoding="utf-8",
    )


def _write_checks(out: Path, market: str, checks: list[dict[str, Any]]) -> None:
    (out / "judging" / f"ip_check_{market}.json").write_text(
        json.dumps({"checks": checks}), encoding="utf-8"
    )


def test_batches_take_the_top_of_each_market_and_number_from_one() -> None:
    rows = [_row("jp", f"j{i}") for i in range(5)] + [
        _row("kr", f"k{i}") for i in range(3)
    ]

    batches = judging.plan_batches(rows, top=3, size=2)

    assert [(b.batch_id, [v["video_id"] for v in b.videos]) for b in batches] == [
        ("jp_01", ["j0", "j1"]),
        ("jp_02", ["j2"]),
        ("kr_01", ["k0", "k1"]),
        ("kr_02", ["k2"]),
    ]
    assert [v["n"] for v in batches[0].videos] == ["1", "2"]


@pytest.mark.parametrize(
    ("judgments", "error"),
    [
        ([_judgment("a")], "b: not judged"),
        ([_judgment("a"), _judgment("b"), _judgment("zz")], "zz: not in this batch"),
        ([_judgment("a"), _judgment("a"), _judgment("b")], "a: judged 2 times"),
        (
            [_judgment("a", look="cartoon"), _judgment("b")],
            "a: look 'cartoon' is not one of",
        ),
        (
            [_judgment("a", based_on="stolen"), _judgment("b")],
            "a: based_on 'stolen' is not one of",
        ),
        (
            [_judgment("a", copyable="maybe"), _judgment("b")],
            "a: copyable 'maybe' is not one of",
        ),
        (
            [_judgment("a", title_meaning=" "), _judgment("b")],
            "a: title_meaning is empty",
        ),
        (
            [_judgment("a", look="photoreal"), _judgment("b")],
            "a: copyable yes needs a drawn look",
        ),
        (
            [_judgment("a", based_on="recap"), _judgment("b")],
            "a: copyable yes needs based_on original",
        ),
        ([_judgment("a", trope=""), _judgment("b")], "a: copyable yes needs a trope"),
        (
            [_judgment("a", trope="exiled healr"), _judgment("b")],
            "a: trope 'exiled healr' is not in the vocabulary",
        ),
        (
            [_judgment("a", trope="new: cursed inn"), _judgment("b")],
            "a: a new trope needs a trope_description",
        ),
    ],
)
def test_a_judged_batch_that_breaks_the_rubric_is_refused(
    judgments: list[dict[str, Any]], error: str
) -> None:
    batch = judging.plan_batches([_row("jp", "a"), _row("jp", "b")], top=50, size=25)[0]

    errors = judging.check_judgments(batch, {"judgments": judgments}, VOCABULARY)

    assert any(e.startswith(error) for e in errors), errors


def test_a_valid_batch_passes_including_a_described_new_trope_and_a_non_story() -> None:
    batch = judging.plan_batches([_row("jp", "a"), _row("jp", "b")], top=50, size=25)[0]
    judgments = [
        _judgment(
            "a",
            trope="new: cursed inn",
            trope_description="an inn that charges in years of life",
        ),
        _judgment("b", look="photoreal", based_on="fan-work", trope="", copyable="no"),
    ]

    assert judging.check_judgments(batch, {"judgments": judgments}, VOCABULARY) == []


def test_merge_keeps_a_video_copyable_only_when_the_existing_work_check_clears_it(
    tmp_path: Path,
) -> None:
    _write_run(
        tmp_path, [_row("jp", v) for v in ("clear", "taken", "murky", "recap")], size=4
    )
    _write_cached_video(tmp_path, "clear", "Story and art: our team.")
    _write_cached_video(tmp_path, "taken", "", tags=["原作"])
    _write_judged(
        tmp_path,
        "jp_01",
        [
            _judgment("clear"),
            _judgment("taken"),
            _judgment(
                "murky",
                trope="new: cursed inn",
                trope_description="an inn that charges in years",
            ),
            _judgment("recap", based_on="recap", trope="", copyable="no"),
        ],
    )
    _write_checks(
        tmp_path,
        "jp",
        [
            {
                "video_id": "clear",
                "description_says": "own_work",
                "description_quote": "Story and art: our team",
                "searched": ["clear", "clear manga"],
                "existing_work": "no",
                "evidence": "no manga or novel by this title",
            },
            {
                "video_id": "taken",
                "description_says": "names_source",
                "description_quote": "原作",
                "existing_work": "yes",
                "evidence": "serialized on Kakuyomu since 2024",
            },
            {
                "video_id": "murky",
                "description_says": "silent",
                "searched": ["murky", "murky novel"],
                "existing_work": "unclear",
                "evidence": "a similar title exists",
                "unclear_why": "close_work",
                "work": "the Kakuyomu novel Cursed Inn",
            },
        ],
    )

    summary = judging.merge(tmp_path, VOCABULARY, skip_ip_check=False)

    with (tmp_path / "judgments.csv").open(encoding="utf-8") as fh:
        rows = {r["video_id"]: r for r in csv.DictReader(fh)}
    assert (rows["clear"]["copyable"], rows["clear"]["based_on"]) == ("yes", "original")
    assert (rows["taken"]["copyable"], rows["taken"]["based_on"]) == ("no", "recap")
    assert "serialized on Kakuyomu" in rows["taken"]["judgment_note"]
    assert rows["clear"]["judgment_note"].endswith(
        'The description says: "Story and art: our team".'
    )
    assert rows["murky"]["copyable"] == "unclear"
    assert (
        rows["murky"]["not_cleared_because"]
        == "close_work=the Kakuyomu novel Cursed Inn"
    )
    assert rows["clear"]["not_cleared_because"] == ""
    assert rows["recap"]["copyable"] == "no"
    assert summary["copyable"] == {"yes": 1, "no": 2, "unclear": 1}
    assert summary["description_read"] == {
        "names_source": 1,
        "own_work": 1,
        "silent": 1,
    }
    assert summary["proposed_tropes"] == []
    assert summary["unjudged_kept_videos"] == 0


def test_merge_refuses_when_a_copyable_video_has_no_existing_work_check(
    tmp_path: Path,
) -> None:
    _write_run(tmp_path, [_row("jp", "a"), _row("jp", "b")])
    _write_judged(tmp_path, "jp_01", [_judgment("a"), _judgment("b")])
    _write_checks(
        tmp_path,
        "jp",
        [
            {
                "video_id": "a",
                "description_says": "silent",
                "searched": ["a", "a manga"],
                "existing_work": "no",
                "evidence": "nothing found",
            }
        ],
    )

    with pytest.raises(SystemExit, match="b: no existing-work check"):
        judging.merge(tmp_path, VOCABULARY, skip_ip_check=False)

    assert not (tmp_path / "judgments.csv").exists()


def test_merge_refuses_an_invalid_judged_batch_and_names_the_file(
    tmp_path: Path,
) -> None:
    _write_run(tmp_path, [_row("jp", "a"), _row("jp", "b")])
    _write_judged(tmp_path, "jp_01", [_judgment("a")])

    with pytest.raises(
        SystemExit, match=r"batch_jp_01\.judged\.json is invalid:\n  b: not judged"
    ):
        judging.merge(tmp_path, VOCABULARY, skip_ip_check=True)


def test_a_cleared_new_trope_is_reported_as_proposed_with_its_videos(
    tmp_path: Path,
) -> None:
    _write_run(tmp_path, [_row("kr", "a"), _row("kr", "b")])
    new = {
        "trope": "new: cursed inn",
        "trope_description": "an inn that charges in years of life",
    }
    _write_judged(tmp_path, "kr_01", [_judgment("a", **new), _judgment("b", **new)])

    summary = judging.merge(tmp_path, VOCABULARY, skip_ip_check=True)

    proposed = json.loads(
        (tmp_path / "judging" / "proposed_tropes.json").read_text(encoding="utf-8")
    )
    assert summary["proposed_tropes"] == ["cursed inn"]
    assert proposed == {
        "cursed inn": {
            "description": "an inn that charges in years of life",
            "video_ids": ["a", "b"],
        }
    }


def _card_row(
    market: str, video_id: str, channel: str, per_month: int, **overrides: str
) -> dict[str, str]:
    base = {
        "market": market,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": f"【異世界漫画】{video_id}",
        "title_meaning": f"meaning of {video_id}",
        "channel": channel,
        "channel_id": channel,
        "subscribers": "1000",
        "duration_s": "600",
        "views_per_month": str(per_month),
        "look": "anime",
        "based_on": "original",
        "trope": "exiled healer",
        "copyable": "yes",
        "not_cleared_because": "",
        "judgment_note": "",
    }
    return {**base, **overrides}


def _cards(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    return judging.build_cards(rows, VOCABULARY, {"exiled healer": "power-fantasy"}, {})


def _rendition(market: str, trope: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "market": market,
        "trope": trope,
        "engine_beats": ["thrown out", "the skill matters", "the group falls apart"],
        "renditions": [
            {"world": "a tram depot", "premise": "p1"},
            {"world": "a lighthouse", "premise": "p2"},
            {"world": "a night market", "premise": "p3"},
        ],
        "hook": "she hands back the key",
        "title_pattern": {"native": "【異世界漫画】…", "meaning": "other-world manga"},
        "avoid": [],
    }
    return {**base, **overrides}


def test_a_card_reads_demand_and_supply_from_the_copyable_videos_only() -> None:
    cards = _cards(
        [
            _card_row("jp", "a", "c1", 300, duration_s="1200"),
            _card_row("jp", "b", "c2", 100),
            _card_row("jp", "c", "c3", 200, subscribers="5000"),
            _card_row(
                "jp",
                "held",
                "c4",
                9000,
                copyable="unclear",
                not_cleared_because="nothing_found",
            ),
            _card_row("jp", "re", "c5", 9000, copyable="no", based_on="reupload"),
        ]
    )

    assert len(cards) == 1
    card = cards[0]
    assert (card["videos"], card["channels"], card["evidence"]) == (3, 3, "measured")
    assert card["median_views_per_month"] == 200
    assert (card["median_length_min"], card["episodes_at_longest_band"]) == (10.0, 10)
    assert card["median_channel_subscribers"] == 1000
    assert (card["language"], card["lane"]) == ("ja", "power-fantasy")
    assert card["description"] == VOCABULARY["exiled healer"]
    assert [v["url"][-1] for v in card["model_videos"]] == ["a", "c", "b"]
    held = card["not_cleared"]
    assert [(v["views_per_month"], v["because"]) for v in held["videos"]] == [
        (9000, ["the title is too generic to search and the description says nothing"])
    ]
    assert card["title_words"] == [{"word": "異世界漫画", "channels": 3}]


@pytest.mark.parametrize(
    "rows",
    [
        [_card_row("kr", "a", "c1", 500), _card_row("kr", "b", "c2", 400)],
        [_card_row("kr", v, "one channel", 500) for v in "abc"],
    ],
    ids=["two videos", "three videos from one channel"],
)
def test_a_card_below_three_videos_on_three_channels_is_an_example(
    rows: list[dict[str, str]],
) -> None:
    assert [c["evidence"] for c in _cards(rows)] == ["example"]


def test_measured_cards_come_before_examples_whatever_the_example_earns() -> None:
    rows = [_card_row("jp", v, f"c{v}", 100) for v in "abc"] + [
        _card_row("jp", "big", "cz", 99999, trope="kind stew")
    ]

    assert [(c["trope"], c["evidence"]) for c in _cards(rows)] == [
        ("exiled healer", "measured"),
        ("kind stew", "example"),
    ]


def test_a_proposed_trope_gets_its_card_with_the_judges_description() -> None:
    cards = judging.build_cards(
        [_card_row("kr", "a", "c1", 100, trope="new: cursed inn")],
        VOCABULARY,
        {},
        {"cursed inn": {"description": "an inn that charges in years of life"}},
    )

    assert [(c["trope"], c["description"], c["lane"]) for c in cards] == [
        ("new: cursed inn", "an inn that charges in years of life", "")
    ]


@pytest.mark.parametrize(
    ("renditions", "error"),
    [
        ([], "jp / exiled healer: no rendition"),
        (
            [_rendition("jp", "exiled healer"), _rendition("kr", "kind stew")],
            "kr / kind stew: not a card of this run",
        ),
        (
            [_rendition("jp", "exiled healer")] * 2,
            "jp / exiled healer: written 2 times",
        ),
        (
            [_rendition("jp", "exiled healer", engine_beats=["one", "two"])],
            "engine_beats must be 3 to 5 sentences",
        ),
        (
            [
                _rendition(
                    "jp", "exiled healer", renditions=[{"world": "w", "premise": "p"}]
                )
            ],
            "renditions must be 3 objects",
        ),
        (
            [
                _rendition(
                    "jp",
                    "exiled healer",
                    renditions=[{"world": "A depot", "premise": "p"}] * 3,
                )
            ],
            "each rendition needs a different world",
        ),
        ([_rendition("jp", "exiled healer", hook=" ")], "hook is empty"),
        (
            [_rendition("jp", "exiled healer", title_pattern={"native": "x"})],
            "title_pattern needs native and meaning",
        ),
        ([_rendition("jp", "exiled healer", avoid="none")], "avoid must be a list"),
    ],
)
def test_renditions_are_held_to_the_cards(
    renditions: list[dict[str, Any]], error: str
) -> None:
    cards = _cards([_card_row("jp", "a", "c1", 100)])

    errors = judging.check_renditions(cards, {"cards": renditions})

    assert any(error in e for e in errors), errors


def _write_card_run(out: Path) -> None:
    rows = [_card_row("jp", v, f"c{v}", 100 * n) for n, v in enumerate("abc", 1)]
    (out / "judging").mkdir(parents=True)
    with (out / "videos.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out / "run.json").write_text(
        json.dumps({"as_of": "2026-11-30T09:00:00+00:00"}), encoding="utf-8"
    )


def test_show_cards_carry_the_numbers_the_starters_and_the_start_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(judging, "load_vocabulary", lambda: VOCABULARY)
    monkeypatch.setattr(judging, "load_lanes", lambda: {})
    _write_card_run(tmp_path)
    assert judging.main(["cards", "--out", str(tmp_path)]) == 0
    (tmp_path / "judging" / "renditions.json").write_text(
        json.dumps({"cards": [_rendition("jp", "exiled healer", avoid=["the golem"])]}),
        encoding="utf-8",
    )

    assert judging.main(["render-cards", "--out", str(tmp_path)]) == 0

    page = (tmp_path / "show_cards.md").read_text(encoding="utf-8")
    assert "Scan of 2026-11-30." in page
    assert "## JP: exiled healer" in page
    assert "**Measured.** 3 cleared videos on 3 channels." in page
    assert "copyable" not in page.casefold() and "held back" not in page.casefold()
    assert (
        "| 200 | 10.0 min (10.0 to 10.0) | 1,000 | anime (3) | not set | ja |" in page
    )
    assert "- *a tram depot.* p1" in page
    assert "about 10 episodes joined" in page
    assert "- the golem" in page
    assert "--language ja --delivery-format landscape" in page


def test_show_cards_are_not_written_from_invalid_renditions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(judging, "load_vocabulary", lambda: VOCABULARY)
    monkeypatch.setattr(judging, "load_lanes", lambda: {})
    _write_card_run(tmp_path)
    judging.main(["cards", "--out", str(tmp_path)])
    (tmp_path / "judging" / "renditions.json").write_text(
        json.dumps({"cards": []}), encoding="utf-8"
    )

    with pytest.raises(
        SystemExit,
        match=r"renditions\.json is invalid:\n  jp / exiled healer: no rendition",
    ):
        judging.main(["render-cards", "--out", str(tmp_path)])

    assert not (tmp_path / "show_cards.md").exists()


def test_cards_refuse_a_videos_file_that_was_never_judged(tmp_path: Path) -> None:
    _write_run(tmp_path, [_row("jp", "a")])

    with pytest.raises(SystemExit, match="has no judgment columns"):
        judging.main(["cards", "--out", str(tmp_path)])


def test_every_shipped_trope_names_a_posting_lane() -> None:
    assert all(judging.load_lanes().values())


def _script_read(video_id: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "video_id": video_id,
        "duration_s": 600,
        "chars_per_minute": 300,
        "peaks": [{"start_s": 400, "end_s": 406, "replay": 1.0, "at_pct": 67}],
        "opening_line": {"at_s": 0, "native": "古いんだよ", "meaning": "That is old."},
        "hook_type": "insult-or-threat",
        "premise_clear_by_s": 20,
        "unfair_moment_s": 5,
        "turn_s": None,
        "beats": [],
        "peak_lines": [
            {
                "start_s": 400,
                "native": "切り替えます",
                "meaning": "We switch.",
                "what_happens": "The turn lands.",
            }
        ],
        "voice": "dialogue",
        "trope_fits": "yes",
        "trope_note": "",
        "existing_work_named": "",
    }
    return {**base, **overrides}


def _write_script_reads(out: Path, reads: list[dict[str, Any]]) -> None:
    (out / "judging" / "teardown.json").write_text(
        json.dumps({"videos": reads}), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("read", "copyable", "note"),
    [
        (_script_read("a"), "yes", ""),
        (
            _script_read("a", existing_work_named="追放の賢者"),
            "unclear",
            "script read: the script names 追放の賢者.",
        ),
        (
            _script_read("a", trope_fits="no", trope_note="It is a cooking show."),
            "unclear",
            "script read: the trope does not fit. It is a cooking show.",
        ),
        (_script_read("a", trope_fits="partly", trope_note="Half."), "yes", ""),
    ],
    ids=["script agrees", "names a work", "trope does not fit", "partly fits"],
)
def test_a_script_read_holds_back_a_video_its_own_script_contradicts(
    tmp_path: Path, read: dict[str, Any], copyable: str, note: str
) -> None:
    _write_run(tmp_path, [_row("jp", "a"), _row("jp", "b")])
    _write_judged(tmp_path, "jp_01", [_judgment("a"), _judgment("b")])
    _write_script_reads(tmp_path, [read])

    summary = judging.merge(tmp_path, VOCABULARY, skip_ip_check=True)

    with (tmp_path / "judgments.csv").open(encoding="utf-8", newline="") as fh:
        merged = {r["video_id"]: r for r in csv.DictReader(fh)}
    assert (merged["a"]["copyable"], merged["a"]["judgment_note"]) == (copyable, note)
    assert merged["b"]["copyable"] == "yes"
    assert summary["script_reads"] == 1
    assert summary["held_by_script_read"] == (["a"] if copyable == "unclear" else [])


def test_a_card_with_a_script_read_needs_an_episode_plan_of_four_takes() -> None:
    cards = judging.build_cards(
        [_card_row("jp", "a", "c1", 100)], VOCABULARY, {}, {}, {"a": _script_read("a")}
    )
    plan = [{"take": n, "does": "d", "evidence": "e"} for n in (1, 2, 3, 4)]

    def errors(**overrides: Any) -> list[str]:
        return judging.check_renditions(
            cards, {"cards": [_rendition("jp", "exiled healer", **overrides)]}
        )

    assert errors(episode_plan=plan) == []
    assert any("episode_plan must be takes 1 to 4" in e for e in errors())
    assert any(
        "episode_plan must be takes 1 to 4" in e for e in errors(episode_plan=plan[:3])
    )
    assert any(
        "episode_plan must be takes 1 to 4" in e
        for e in errors(episode_plan=[{**t, "evidence": " "} for t in plan])
    )


def test_a_card_without_a_script_read_takes_no_episode_plan() -> None:
    cards = _cards([_card_row("jp", "a", "c1", 100)])
    plan = [{"take": n, "does": "d", "evidence": "e"} for n in (1, 2, 3, 4)]

    errors = judging.check_renditions(
        cards, {"cards": [_rendition("jp", "exiled healer", episode_plan=plan)]}
    )

    assert any("episode_plan needs a script read" in e for e in errors)


def test_a_show_card_shows_what_the_model_video_does_and_the_episode_plan() -> None:
    cards = judging.build_cards(
        [_card_row("jp", "a", "c1", 100)], VOCABULARY, {}, {}, {"a": _script_read("a")}
    )
    plan = [
        {"take": n, "does": f"take {n} does this.", "evidence": f"video a at 0:0{n}"}
        for n in (1, 2, 3, 4)
    ]

    page = judging.render_show_cards(
        cards, [_rendition("jp", "exiled healer", episode_plan=plan)], "2026-11-30"
    )

    assert (
        "| [meaning of a](https://www.youtube.com/watch?v=a) | 古いんだよ (That is old.) | "
        "insult-or-threat | 0:20 | 0:05 | not in the excerpt | dialogue | 300 |" in page
    )
    assert (
        "- 6:40 of 10:00, replay 1.0: The turn lands. 切り替えます (We switch.)" in page
    )
    assert "1. take 1 does this. *Based on: video a at 0:01*" in page
    assert page.index("Episode plan, 4 takes") < page.index("**Start it.**")


def test_a_show_card_without_a_script_read_has_no_episode_plan() -> None:
    cards = _cards([_card_row("jp", "a", "c1", 100)])

    page = judging.render_show_cards(
        cards, [_rendition("jp", "exiled healer")], "2026-11-30"
    )

    assert "Episode plan" not in page and "What the model videos do" not in page


def test_the_merged_file_has_exactly_the_columns_the_traction_report_reads() -> None:
    assert judging.JUDGMENTS_COLUMNS == ["video_id", *ynt.JUDGMENT_COLUMNS]
    assert judging.JUDGING_DIR and ynt.JUDGMENTS_FILE == "judgments.csv"


def test_the_shipped_vocabulary_loads_with_a_description_for_every_trope() -> None:
    vocabulary = judging.load_vocabulary()

    assert len(vocabulary) >= 10
    assert all(
        name == name.strip() and description for name, description in vocabulary.items()
    )


def test_an_unclear_check_must_say_why_and_name_a_close_work() -> None:
    base = {
        "video_id": "v",
        "description_says": "silent",
        "searched": ["동거", "동거 웹툰"],
        "existing_work": "unclear",
        "evidence": "searched the title",
    }
    candidates = {"v": {"description": "", "tags": []}}
    assert judging.check_ip_checks(candidates, {"checks": [base]}) == [
        "v: existing_work unclear needs unclear_why, one of close_work, nothing_found, no_search"
    ]
    assert judging.check_ip_checks(
        candidates, {"checks": [{**base, "unclear_why": "close_work"}]}
    ) == ["v: unclear_why close_work needs the work's name in work"]
    assert (
        judging.check_ip_checks(
            candidates, {"checks": [{**base, "unclear_why": "nothing_found"}]}
        )
        == []
    )


def test_a_video_keeps_every_reason_it_was_not_cleared() -> None:
    row = judging.apply_ip_check(
        {
            "video_id": "v",
            "look": "anime",
            "based_on": "original",
            "trope": "exiled healer",
            "copyable": "yes",
        },
        {
            "existing_work": "unclear",
            "evidence": "thin",
            "unclear_why": "nothing_found",
        },
    )
    row = judging.apply_script_read(
        row, {"existing_work_named": "Healer; Reborn", "trope_fits": "no"}
    )
    assert row["copyable"] == "unclear"
    assert judging.not_cleared_reasons(row["not_cleared_because"]) == [
        "the title is too generic to search and the description says nothing",
        "its own script names a published work (Healer, Reborn)",
        "its script does not tell this trope",
    ]


def test_a_trope_with_no_cleared_video_is_listed_with_the_count_per_reason() -> None:
    rows = [
        _card_row(
            "kr",
            "a",
            "c1",
            500,
            trope="exiled healer",
            copyable="unclear",
            not_cleared_because="nothing_found",
        ),
        _card_row(
            "kr",
            "b",
            "c2",
            300,
            trope="exiled healer",
            copyable="unclear",
            not_cleared_because="nothing_found",
        ),
        _card_row(
            "kr",
            "c",
            "c2",
            100,
            trope="exiled healer",
            copyable="unclear",
            not_cleared_because="close_work=a Naver webtoon; script_off_trope",
        ),
    ]
    assert _cards(rows) == []
    (entry,) = judging.not_cleared_tropes(rows)
    assert (
        entry["market"],
        entry["trope"],
        len(entry["videos"]),
        entry["channels"],
    ) == ("kr", "exiled healer", 3, 2)
    assert entry["median_views_per_month"] == 300
    assert entry["reasons"] == [
        {
            "reason": "the title is too generic to search and the description says nothing",
            "videos": 2,
        },
        {
            "reason": "a published work has a close premise (a Naver webtoon)",
            "videos": 1,
        },
        {"reason": "its script does not tell this trope", "videos": 1},
    ]
    page = judging.render_show_cards([], [], "2026-12-01", [entry])
    assert "## Tropes with no cleared video" in page
    assert (
        "| KR | exiled healer | 3 | 2 | 300 | 2 videos: the title is too generic to search and the description says nothing; "
        "1 video: a published work has a close premise (a Naver webtoon); 1 video: its script does not tell this trope |"
    ) in page


def test_candidates_carry_each_videos_own_description_and_tags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_run(tmp_path, [_row("jp", "a"), _row("jp", "b")])
    shipped = next(iter(judging.load_vocabulary()))
    _write_judged(
        tmp_path,
        "jp_01",
        [_judgment("a", trope=shipped), _judgment("b", trope=shipped)],
    )
    _write_cached_video(tmp_path, "a", "企画・原作: 当チャンネル", tags=["オリジナル"])

    judging.main(["candidates", "--out", str(tmp_path), "--market", "jp"])

    listed = {
        c["video_id"]: c for c in json.loads(capsys.readouterr().out)["candidates"]
    }
    assert (listed["a"]["description"], listed["a"]["tags"]) == (
        "企画・原作: 当チャンネル",
        ["オリジナル"],
    )
    assert (listed["b"]["description"], listed["b"]["tags"]) == ("", [])


_OWN_WORDS = {
    "v": {
        "description": "This story is from the radio show Night Letters. Thanks for listening!",
        "tags": ["Night Letters", "anime"],
    }
}


def _check(**overrides: Any) -> dict[str, Any]:
    base = {
        "video_id": "v",
        "description_says": "names_source",
        "description_quote": "from the radio show Night Letters",
        "existing_work": "yes",
        "evidence": "the description names the show",
    }
    return {**base, **overrides}


@pytest.mark.parametrize(
    ("check", "error"),
    [
        (
            _check(description_says=None),
            "v: description_says None is not one of names_source ("
            + judging.DESCRIPTION_SAYS["names_source"]
            + "); own_work (",
        ),
        (
            _check(existing_work="no"),
            "v: the description names a source, so existing_work is yes, "
            "or unclear with unclear_why close_work and the source in work",
        ),
        (
            _check(existing_work="unclear", unclear_why="nothing_found"),
            "v: the description names a source, so existing_work is yes, "
            "or unclear with unclear_why close_work and the source in work",
        ),
        (
            _check(description_quote="adapted from a light novel"),
            "v: description_says names_source needs description_quote, words copied from the "
            "video's description or one of its tags",
        ),
        (
            _check(
                description_says="own_work",
                existing_work="no",
                description_quote="",
                searched=["q", "q manga"],
            ),
            "v: description_says own_work needs description_quote, words copied from the "
            "video's description or one of its tags",
        ),
        (
            _check(description_quote="!!"),
            "v: description_says names_source needs description_quote, words copied from the "
            "video's description or one of its tags",
        ),
    ],
    ids=[
        "no description_says",
        "names a source but cleared",
        "names a source but nothing found",
        "quote not in the description",
        "own work without a quote",
        "quote with no letters",
    ],
)
def test_a_check_must_rest_on_what_the_description_says(
    check: dict[str, Any], error: str
) -> None:
    errors = judging.check_ip_checks(_OWN_WORDS, {"checks": [check]})

    assert len(errors) == 1 and errors[0].startswith(error), errors


@pytest.mark.parametrize(
    "check",
    [
        _check(description_quote="FROM the radio-show  night letters!"),
        _check(description_quote="Night Letters"),
        _check(
            existing_work="unclear",
            unclear_why="close_work",
            work="the radio show Night Letters",
        ),
        _check(
            description_says="silent",
            description_quote="",
            existing_work="no",
            searched=["밤의 편지", "밤의 편지 웹툰"],
        ),
    ],
    ids=[
        "quote differs in spacing, case and punctuation",
        "a tag as the quote",
        "names a source, close work",
        "silent needs no quote",
    ],
)
def test_a_check_that_rests_on_the_description_passes(check: dict[str, Any]) -> None:
    assert judging.check_ip_checks(_OWN_WORDS, {"checks": [check]}) == []


_SEARCHED_ERROR = "v: searched needs the queries you ran for this video"


@pytest.mark.parametrize(
    ("check", "error"),
    [
        (
            _check(description_says="silent", existing_work="no", searched=["동거"]),
            _SEARCHED_ERROR,
        ),
        (
            _check(
                description_says="silent",
                existing_work="no",
                searched=["동거 웹툰", " 동거 웹툰 "],
            ),
            _SEARCHED_ERROR,
        ),
        (
            _check(description_says="silent", existing_work="no"),
            _SEARCHED_ERROR,
        ),
        (
            _check(
                description_says="own_work",
                description_quote="Night Letters",
                existing_work="unclear",
                unclear_why="nothing_found",
                searched=["동거", "동거 웹툰"],
            ),
            "v: nothing_found is only for a silent description",
        ),
    ],
    ids=[
        "one query",
        "two identical queries",
        "no searched",
        "nothing found with own work",
    ],
)
def test_a_check_must_record_the_searches_it_ran(
    check: dict[str, Any], error: str
) -> None:
    errors = judging.check_ip_checks(_OWN_WORDS, {"checks": [check]})

    assert len(errors) == 1 and errors[0].startswith(error), errors


@pytest.mark.parametrize(
    "check",
    [
        _check(),
        _check(
            description_says="silent",
            existing_work="unclear",
            unclear_why="no_search",
            evidence="the search tool returned an error",
        ),
        _check(
            description_says="silent",
            existing_work="no",
            searched=["밤의 편지", "밤의 편지 웹툰"],
        ),
        _check(
            description_says="silent",
            existing_work="unclear",
            unclear_why="nothing_found",
            searched=["동거", "동거 웹툰"],
        ),
    ],
    ids=[
        "names a source without searches",
        "search could not run",
        "silent, two queries, cleared",
        "silent, generic title, nothing found",
    ],
)
def test_a_check_with_the_searches_it_needs_passes(check: dict[str, Any]) -> None:
    assert judging.check_ip_checks(_OWN_WORDS, {"checks": [check]}) == []
