"""Batch, validate and merge the judgment pass that follows ``youtube_native_traction.py``.

Whether a video is a drawn-look original with a trope we can rebuild cannot be read from metadata; someone has to
look. This script is the contract around that looking, so a person or an agent can do it and the result is checked
the same way:

``batches``     cut the top kept videos of each market into numbered thumbnail sheets plus a list per batch
``validate``    check one judged batch against the rubric's enums, the trope vocabulary and the batch's own ids
``candidates``  list a market's videos judged copyable, with their own description and tags, for the existing-work check
``merge``       apply the existing-work checks, and the script reads when there are any, and write
                ``<out>/judgments.csv`` for the traction report
``cards``       gather the numbers behind each copyable trope into one show card per market and trope
``render-cards``  check the written renditions against the cards and write ``<out>/show_cards.md``

Files live under ``<out>/judging/``::

    batch_jp_01.json         the batch: its videos, numbered as on the sheet
    batch_jp_01.jpg          the thumbnail sheet
    batch_jp_01.judged.json  {"judgments": [{video_id, title_meaning, look, based_on, trope, trope_description?,
                             copyable, note?}]}, written by whoever judged the batch
    ip_check_jp.json         {"checks": [{video_id, description_says, description_quote?, searched?, existing_work,
                             evidence, unclear_why?, work?}]}, written by the existing-work check
    teardown.json            {"videos": [...]}, the valid script reads, written by ``youtube_trope_teardown.py collect``
    cards.json               {"cards": [...]}, the numbers per copyable trope, written by ``cards``
    renditions.json          {"cards": [{market, trope, engine_beats, renditions, hook, title_pattern, avoid,
                             episode_plan}]},
                             written by whoever turns each card's trope into stories of our own

Run::

    uv run --with pillow python scripts/youtube_trope_judging.py batches --out <out> --top 50
    uv run python scripts/youtube_trope_judging.py validate --out <out> --batch jp_01
    uv run python scripts/youtube_trope_judging.py candidates --out <out> --market jp
    uv run python scripts/youtube_trope_judging.py merge --out <out>
    uv run python scripts/youtube_trope_judging.py cards --out <out>
    uv run python scripts/youtube_trope_judging.py render-cards --out <out>

The rubric the judgments follow is ``.claude/skills/youtube-trope-scan/RUBRIC.md``.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
import sys
import unicodedata
import urllib.request
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.youtube_trope_teardown import letters

VOCABULARY_FILE = Path(__file__).with_name("youtube_trope_vocabulary.json")
JUDGING_DIR = "judging"
JUDGMENTS_COLUMNS = [
    "video_id",
    "title_meaning",
    "look",
    "based_on",
    "trope",
    "copyable",
    "not_cleared_because",
    "judgment_note",
]
NEW_TROPE_PREFIX = "new: "

LOOKS = (
    "anime",
    "manga",
    "story-toon",
    "3d-or-ai-comic",
    "photoreal",
    "live-action",
    "other",
)
DRAWN_LOOKS = frozenset({"anime", "manga", "story-toon"})
BASED_ON = (
    "original",
    "reupload",
    "recap",
    "fan-work",
    "official",
    "paid-promo",
    "import",
    "not-a-story",
    "unclear",
)
COPYABLE = ("yes", "no", "unclear")
EXISTING_WORK = ("yes", "no", "unclear")
#: Why the existing-work check could not clear a video (``existing_work`` "unclear").
UNCLEAR_WHY = ("close_work", "nothing_found", "no_search")
#: What the video's own description and tags say about where its story comes from. Every value but ``silent``
#: needs a ``description_quote`` copied from them.
DESCRIPTION_SAYS = {
    "names_source": "names where the story comes from: a published work, a broadcast or radio show, another "
    "creator, or that the video is a retelling",
    "own_work": "says the channel made the story itself and names no source",
    "silent": "says nothing about where the story comes from, or is empty",
}
#: Every reason a video judged copyable is not cleared to adapt, in plain words. ``{work}`` is the published work named.
NOT_CLEARED_REASONS = {
    "close_work": "a published work has a close premise ({work})",
    "nothing_found": "the title is too generic to search and the description says nothing",
    "no_search": "the search could not run",
    "script_names_work": "its own script names a published work ({work})",
    "script_off_trope": "its script does not tell this trope",
}

CARDS_FILE = "cards.json"
RENDITIONS_FILE = "renditions.json"
SCRIPT_READS_FILE = "teardown.json"
TAKES_PER_EPISODE = 4
SHOW_CARDS_FILE = "show_cards.md"
MEASURED_MIN = 3
MODEL_VIDEOS_SHOWN = 3
TITLE_WORDS_SHOWN = 8
RENDITIONS_PER_CARD = 3
MIN_BEATS, MAX_BEATS = 3, 5
LONGEST_BAND_S = 60
MARKET_LANGUAGE = {"jp": "ja", "kr": "ko"}

SHEET_COLUMNS = 5
THUMB_W, THUMB_H = 320, 180


@dataclass(frozen=True)
class Batch:
    batch_id: str
    market: str
    videos: tuple[dict[str, str], ...]


def judging_dir(out: Path) -> Path:
    return out / JUDGING_DIR


def load_vocabulary(path: Path = VOCABULARY_FILE) -> dict[str, str]:
    """Trope name to description. The fixed list every video is checked against."""
    return {
        entry["name"]: entry["description"]
        for entry in json.loads(path.read_text(encoding="utf-8"))
    }


def load_lanes(path: Path = VOCABULARY_FILE) -> dict[str, str]:
    """Trope name to the posting lane it fits (docs/content-ops/posting.md)."""
    return {
        entry["name"]: entry.get("lane", "")
        for entry in json.loads(path.read_text(encoding="utf-8"))
    }


def video_id_of(row: Mapping[str, str]) -> str:
    return row["url"].rsplit("v=", 1)[-1]


def plan_batches(rows: Sequence[Mapping[str, str]], top: int, size: int) -> list[Batch]:
    """The first ``top`` rows of each market (videos.csv is already ranked), in batches of ``size`` per market."""
    batches = []
    for market in dict.fromkeys(row["market"] for row in rows):
        picked = [row for row in rows if row["market"] == market][:top]
        for start in range(0, len(picked), size):
            videos = tuple(
                {
                    "n": str(n),
                    "video_id": video_id_of(row),
                    "url": row["url"],
                    "title": row["title"],
                    "channel": row["channel"],
                    "subscribers": row["subscribers"],
                    "duration_s": row["duration_s"],
                    "views_per_month": row["views_per_month"],
                    "tags": row["tags"],
                }
                for n, row in enumerate(picked[start : start + size], 1)
            )
            batches.append(Batch(f"{market}_{start // size + 1:02d}", market, videos))
    return batches


def read_videos(out: Path) -> list[dict[str, str]]:
    path = out / "videos.csv"
    if not path.exists():
        raise SystemExit(
            f"{path} is missing. Run scripts/youtube_native_traction.py into this --out first."
        )
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"{path} is missing.") from None
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}") from None


def load_batches(out: Path) -> list[Batch]:
    paths = sorted(
        p
        for p in judging_dir(out).glob("batch_*.json")
        if not p.name.endswith(".judged.json")
    )
    if not paths:
        raise SystemExit(
            f"No batches under {judging_dir(out)}. Run the `batches` command first."
        )
    return [
        Batch(raw["batch"], raw["market"], tuple(raw["videos"]))
        for raw in map(_read_json, paths)
    ]


def check_judgments(
    batch: Batch, judged: Any, vocabulary: Mapping[str, str]
) -> list[str]:
    """Every way ``judged`` breaks the contract for ``batch``; empty when it is valid."""
    rows = judged.get("judgments") if isinstance(judged, dict) else None
    if not isinstance(rows, list):
        return ['the file must be an object with a "judgments" list']
    errors = []
    expected = [v["video_id"] for v in batch.videos]
    seen = [str(row.get("video_id")) for row in rows if isinstance(row, dict)]
    errors += [f"{vid}: not judged" for vid in expected if vid not in seen]
    errors += [
        f"{vid}: not in this batch"
        for vid in dict.fromkeys(seen)
        if vid not in expected
    ]
    errors += [
        f"{vid}: judged {seen.count(vid)} times"
        for vid in dict.fromkeys(seen)
        if seen.count(vid) > 1
    ]
    for row in rows:
        if not isinstance(row, dict):
            errors.append("a judgment is not an object")
            continue
        vid = str(row.get("video_id"))
        look, based_on, copyable = (
            row.get("look"),
            row.get("based_on"),
            row.get("copyable"),
        )
        trope = str(row.get("trope") or "")
        if look not in LOOKS:
            errors.append(f"{vid}: look {look!r} is not one of {', '.join(LOOKS)}")
        if based_on not in BASED_ON:
            errors.append(
                f"{vid}: based_on {based_on!r} is not one of {', '.join(BASED_ON)}"
            )
        if copyable not in COPYABLE:
            errors.append(
                f"{vid}: copyable {copyable!r} is not one of {', '.join(COPYABLE)}"
            )
        if not str(row.get("title_meaning") or "").strip():
            errors.append(f"{vid}: title_meaning is empty")
        if copyable == "yes":
            if look not in DRAWN_LOOKS:
                errors.append(
                    f"{vid}: copyable yes needs a drawn look ({', '.join(sorted(DRAWN_LOOKS))}), not {look}"
                )
            if based_on != "original":
                errors.append(
                    f"{vid}: copyable yes needs based_on original, not {based_on}"
                )
            if not trope:
                errors.append(f"{vid}: copyable yes needs a trope")
        if trope.startswith(NEW_TROPE_PREFIX):
            if not trope[len(NEW_TROPE_PREFIX) :].strip():
                errors.append(
                    f"{vid}: a new trope needs a name after {NEW_TROPE_PREFIX!r}"
                )
            if not str(row.get("trope_description") or "").strip():
                errors.append(f"{vid}: a new trope needs a trope_description")
        elif trope and trope not in vocabulary:
            errors.append(
                f"{vid}: trope {trope!r} is not in the vocabulary; use an exact name, "
                f"or propose one as {NEW_TROPE_PREFIX!r}<name> with a trope_description"
            )
    return errors


def load_judged(
    out: Path, batch: Batch, vocabulary: Mapping[str, str]
) -> list[dict[str, Any]]:
    path = judging_dir(out) / f"batch_{batch.batch_id}.judged.json"
    judged = _read_json(path)
    errors = check_judgments(batch, judged, vocabulary)
    if errors:
        raise SystemExit(f"{path} is invalid:\n" + "\n".join(f"  {e}" for e in errors))
    return [dict(row) for row in judged["judgments"]]


def own_words(out: Path, video_id: str) -> dict[str, Any]:
    """The video's own description and tags, from the scan's cache; empty when the scan cached neither."""
    path = out / "raw" / "videos" / f"{video_id}.json"
    info = _read_json(path) if path.exists() else {}
    return {
        "description": str(info.get("description") or ""),
        "tags": [str(tag) for tag in info.get("tags") or []],
    }


def _description_errors(
    row: Mapping[str, Any], words: Mapping[str, Any] | None
) -> list[str]:
    vid, says = row.get("video_id"), row.get("description_says")
    if says not in DESCRIPTION_SAYS:
        return [
            f"{vid}: description_says {says!r} is not one of "
            + "; ".join(f"{name} ({means})" for name, means in DESCRIPTION_SAYS.items())
        ]
    errors = []
    if says == "names_source" and not (
        row.get("existing_work") == "yes"
        or (
            row.get("existing_work") == "unclear"
            and row.get("unclear_why") == "close_work"
        )
    ):
        errors.append(
            f"{vid}: the description names a source, so existing_work is yes, "
            "or unclear with unclear_why close_work and the source in work"
        )
    if says != "silent" and words is not None:
        quote = letters(str(row.get("description_quote") or ""))
        tags = {letters(tag) for tag in words["tags"]}
        if not quote or (
            quote not in letters(words["description"]) and quote not in tags
        ):
            errors.append(
                f"{vid}: description_says {says} needs description_quote, words copied from the "
                "video's description or one of its tags"
            )
    return errors


def _search_errors(row: Mapping[str, Any]) -> list[str]:
    vid, says = row.get("video_id"), row.get("description_says")
    why = row.get("unclear_why") if row.get("existing_work") == "unclear" else None
    errors = []
    # names_source is already refused for nothing_found by its own rule, with its own message.
    if why == "nothing_found" and says == "own_work":
        errors.append(
            f"{vid}: nothing_found is only for a silent description whose title states no premise "
            "to search for; with own_work and no published work found, existing_work is no"
        )
    searched = row.get("searched")
    queries = (
        {q.strip() for q in searched if isinstance(q, str) and q.strip()}
        if isinstance(searched, list)
        else set()
    )
    if says in ("own_work", "silent") and why != "no_search" and len(queries) < 2:
        errors.append(
            f"{vid}: searched needs the queries you ran for this video, at least two different ones: "
            "the title's distinctive phrase, and that phrase or the premise with a format word"
        )
    return errors


def check_ip_checks(candidates: Mapping[str, Mapping[str, Any]], raw: Any) -> list[str]:
    """Every way ``raw`` breaks the contract; ``candidates`` maps each copyable video to its ``own_words``."""
    rows = raw.get("checks") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return ['the file must be an object with a "checks" list']
    errors = []
    seen = [str(row.get("video_id")) for row in rows if isinstance(row, dict)]
    errors += [
        f"{vid}: no existing-work check" for vid in candidates if vid not in seen
    ]
    errors += [
        f"{vid}: not a copyable candidate of this market"
        for vid in dict.fromkeys(seen)
        if vid not in candidates
    ]
    for row in rows:
        if not isinstance(row, dict):
            errors.append("a check is not an object")
        elif row.get("existing_work") not in EXISTING_WORK:
            errors.append(
                f"{row.get('video_id')}: existing_work {row.get('existing_work')!r} is not one of "
                f"{', '.join(EXISTING_WORK)}"
            )
        elif not str(row.get("evidence") or "").strip():
            errors.append(f"{row.get('video_id')}: evidence is empty")
        elif (
            row["existing_work"] == "unclear"
            and row.get("unclear_why") not in UNCLEAR_WHY
        ):
            errors.append(
                f"{row.get('video_id')}: existing_work unclear needs unclear_why, one of {', '.join(UNCLEAR_WHY)}"
            )
        elif (
            row.get("unclear_why") == "close_work"
            and not str(row.get("work") or "").strip()
        ):
            errors.append(
                f"{row.get('video_id')}: unclear_why close_work needs the work's name in work"
            )
        if isinstance(row, dict):
            errors += _description_errors(row, candidates.get(str(row.get("video_id"))))
            errors += _search_errors(row)
    return errors


def _because(code: str, work: str = "") -> str:
    """One ``not_cleared_because`` entry: the reason's code, and the work it names after ``=``."""
    work = " ".join(work.replace(";", ",").split())
    return f"{code}={work}" if work else code


def not_cleared_reasons(value: str) -> list[str]:
    """A ``not_cleared_because`` cell in plain words, one per reason."""
    words = []
    for entry in filter(None, (part.strip() for part in value.split(";"))):
        code, _, work = entry.partition("=")
        template = NOT_CLEARED_REASONS.get(code, code)
        words.append(
            template.format(work=work or "not named")
            if "{work}" in template
            else template
        )
    return words


def apply_ip_check(
    judgment: Mapping[str, Any], check: Mapping[str, Any] | None
) -> dict[str, str]:
    """One judgments.csv row. A copyable video stays copyable only when the existing-work check says ``no``."""
    row = {
        "video_id": str(judgment["video_id"]),
        "title_meaning": str(judgment.get("title_meaning") or ""),
        "look": str(judgment["look"]),
        "based_on": str(judgment["based_on"]),
        "trope": str(judgment.get("trope") or ""),
        "copyable": str(judgment["copyable"]),
        "not_cleared_because": "",
        "judgment_note": str(judgment.get("note") or ""),
    }
    if row["copyable"] != "yes" or check is None:
        return row
    verdict = check["existing_work"]
    note = f"existing-work check: {verdict}. {check['evidence']}".strip()
    if check.get("description_quote"):
        note += f' The description says: "{check["description_quote"]}".'
    row["judgment_note"] = (
        f"{row['judgment_note']} | {note}" if row["judgment_note"] else note
    )
    if verdict == "yes":
        row.update(copyable="no", based_on="recap")
    elif verdict == "unclear":
        row["copyable"] = "unclear"
        row["not_cleared_because"] = _because(
            str(check.get("unclear_why") or "nothing_found"),
            str(check.get("work") or ""),
        )
    return row


def load_script_reads(out: Path) -> dict[str, dict[str, Any]]:
    """Video id to its script read. Empty until ``youtube_trope_teardown.py collect`` has run."""
    path = judging_dir(out) / SCRIPT_READS_FILE
    if not path.exists():
        return {}
    return {str(v["video_id"]): v for v in _read_json(path)["videos"]}


def apply_script_read(
    row: Mapping[str, str], read: Mapping[str, Any] | None
) -> dict[str, str]:
    """A copyable video is not cleared when its own script names a published work or does not show the trope.

    Both reasons are kept when both hold, and a video the existing-work check already left uncleared keeps its
    reason and gains these.
    """
    row = dict(row)
    if row["copyable"] not in ("yes", "unclear") or read is None:
        return row
    named = str(read.get("existing_work_named") or "").strip()
    found = []
    if named:
        found.append(
            (
                _because("script_names_work", named),
                f"script read: the script names {named}.",
            )
        )
    if read.get("trope_fits") == "no":
        found.append(
            (
                "script_off_trope",
                f"script read: the trope does not fit. {read.get('trope_note') or ''}".strip(),
            )
        )
    if not found:
        return row
    row["copyable"] = "unclear"
    row["not_cleared_because"] = "; ".join(
        filter(None, [row.get("not_cleared_because", ""), *(f[0] for f in found)])
    )
    for _code, note in found:
        row["judgment_note"] = (
            f"{row['judgment_note']} | {note}" if row["judgment_note"] else note
        )
    return row


def merge(
    out: Path, vocabulary: Mapping[str, str], skip_ip_check: bool
) -> dict[str, Any]:
    """Validate every judged batch and existing-work check, then write judgments.csv and the proposed tropes."""
    batches = load_batches(out)
    script_reads = load_script_reads(out)
    held_by_script = []
    rows: list[dict[str, str]] = []
    proposed: dict[str, dict[str, Any]] = {}
    description_read = dict.fromkeys(DESCRIPTION_SAYS, 0)
    for market in dict.fromkeys(b.market for b in batches):
        judged = [
            j
            for b in batches
            if b.market == market
            for j in load_judged(out, b, vocabulary)
        ]
        candidates = {
            str(j["video_id"]): own_words(out, str(j["video_id"]))
            for j in judged
            if j["copyable"] == "yes"
        }
        checks: dict[str, Mapping[str, Any]] = {}
        if not skip_ip_check and candidates:
            path = judging_dir(out) / f"ip_check_{market}.json"
            raw = _read_json(path)
            errors = check_ip_checks(candidates, raw)
            if errors:
                raise SystemExit(
                    f"{path} is invalid:\n" + "\n".join(f"  {e}" for e in errors)
                )
            checks = {str(c["video_id"]): c for c in raw["checks"]}
            for check in checks.values():
                description_read[check["description_says"]] += 1
        for judgment in judged:
            checked = apply_ip_check(judgment, checks.get(str(judgment["video_id"])))
            row = apply_script_read(checked, script_reads.get(checked["video_id"]))
            if row["copyable"] != checked["copyable"]:
                held_by_script.append(row["video_id"])
            rows.append(row)
            if row["trope"].startswith(NEW_TROPE_PREFIX) and row["copyable"] == "yes":
                entry = proposed.setdefault(
                    row["trope"][len(NEW_TROPE_PREFIX) :].strip(),
                    {
                        "description": str(judgment.get("trope_description") or ""),
                        "video_ids": [],
                    },
                )
                entry["video_ids"].append(row["video_id"])
    with (out / "judgments.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=JUDGMENTS_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    (judging_dir(out) / "proposed_tropes.json").write_text(
        json.dumps(proposed, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return {
        "judged": len(rows),
        "copyable": {v: sum(1 for r in rows if r["copyable"] == v) for v in COPYABLE},
        "existing_work_check": "skipped" if skip_ip_check else "applied",
        "description_read": description_read,
        "script_reads": len(script_reads),
        "held_by_script_read": held_by_script,
        "proposed_tropes": sorted(proposed),
        "unjudged_kept_videos": len(read_videos(out)) - len(rows),
    }


_TITLE_SPLIT = re.compile(r"[\s【】「」『』|｜#]+")


def _channel_of(row: Mapping[str, str]) -> str:
    return row.get("channel_id") or row["channel"]


def shared_title_words(rows: Sequence[Mapping[str, str]]) -> list[dict[str, Any]]:
    """Title words used by two or more channels among ``rows``, most shared first.

    Counted per channel, so one channel's series cannot fill the list with its own name.
    """
    channels: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        folded = unicodedata.normalize("NFKC", row["title"]).casefold()
        for word in _TITLE_SPLIT.split(folded):
            if len(word) > 1:
                channels[word].add(_channel_of(row))
    repeated = [(w, len(cs)) for w, cs in channels.items() if len(cs) >= 2]
    repeated.sort(key=lambda wc: (-wc[1], wc[0]))
    return [{"word": w, "channels": n} for w, n in repeated[:TITLE_WORDS_SHOWN]]


def _minutes(seconds: float) -> float:
    return round(seconds / 60, 1)


def _model_video(
    row: Mapping[str, str], script_reads: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    return {
        "script": script_reads.get(video_id_of(row)),
        "url": row["url"],
        "title": row["title"],
        "title_meaning": row["title_meaning"],
        "views_per_month": round(float(row["views_per_month"])),
        "length_min": _minutes(float(row["duration_s"])),
        "channel": row["channel"],
        "subscribers": int(row["subscribers"]) if row["subscribers"] else None,
        "note": row["judgment_note"],
    }


def _not_cleared(rows: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """The videos of one trope that were not cleared to adapt, and how many fall under each reason."""
    videos = [
        {
            "url": r["url"],
            "title_meaning": r["title_meaning"],
            "views_per_month": round(float(r["views_per_month"])),
            "because": not_cleared_reasons(r.get("not_cleared_because") or "")
            or ["no reason was recorded"],
        }
        for r in sorted(rows, key=lambda r: -float(r["views_per_month"]))
    ]
    reasons: dict[str, int] = defaultdict(int)
    for video in videos:
        for reason in video["because"]:
            reasons[reason] += 1
    return {
        "videos": videos,
        "reasons": [
            {"reason": r, "videos": n}
            for r, n in sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }


def not_cleared_tropes(rows: Sequence[Mapping[str, str]]) -> list[dict[str, Any]]:
    """Per market and trope with no cleared video, the videos that were not cleared and why.

    These tropes get no show card, so this is the only place their numbers and reasons are kept.
    Their views are left out of the demand numbers until a video is cleared.
    """
    cleared = {
        (r["market"], r["trope"])
        for r in rows
        if r.get("trope") and r.get("copyable") == "yes"
    }
    held: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    for row in rows:
        key = (row["market"], row.get("trope") or "")
        if key[1] and row.get("copyable") == "unclear" and key not in cleared:
            held[key].append(row)
    entries = [
        {
            "market": market,
            "trope": trope,
            "channels": len({_channel_of(r) for r in videos}),
            "median_views_per_month": round(
                statistics.median(float(r["views_per_month"]) for r in videos)
            ),
            **_not_cleared(videos),
        }
        for (market, trope), videos in held.items()
    ]
    return sorted(
        entries,
        key=lambda e: (e["market"], -len(e["videos"]), -e["median_views_per_month"]),
    )


def build_cards(
    rows: Sequence[Mapping[str, str]],
    vocabulary: Mapping[str, str],
    lanes: Mapping[str, str],
    proposed: Mapping[str, Mapping[str, Any]],
    script_reads: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One show card per market and trope that has a copyable video, from the judged rows of videos.csv.

    A card is ``measured`` with three or more copyable videos on three or more channels; below that it is an
    ``example``. Measured cards come first, then the higher median views per month.
    """
    script_reads = script_reads or {}
    copyable: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    held: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    for row in rows:
        if row.get("trope") and row.get("copyable") in ("yes", "unclear"):
            target = copyable if row["copyable"] == "yes" else held
            target[row["market"], row["trope"]].append(row)
    cards = []
    for (market, trope), unsorted in copyable.items():
        videos = sorted(unsorted, key=lambda r: -float(r["views_per_month"]))
        channels = {_channel_of(r) for r in videos}
        lengths = [float(r["duration_s"]) for r in videos]
        subscribers = [int(r["subscribers"]) for r in videos if r["subscribers"]]
        looks: dict[str, int] = defaultdict(int)
        for r in videos:
            looks[r["look"]] += 1
        proposal = proposed.get(trope.removeprefix(NEW_TROPE_PREFIX), {})
        cards.append(
            {
                "market": market,
                "language": MARKET_LANGUAGE.get(market, ""),
                "trope": trope,
                "description": vocabulary.get(trope)
                or str(proposal.get("description") or ""),
                "lane": lanes.get(trope, ""),
                "evidence": "measured"
                if min(len(videos), len(channels)) >= MEASURED_MIN
                else "example",
                "videos": len(videos),
                "channels": len(channels),
                "median_views_per_month": round(
                    statistics.median(float(r["views_per_month"]) for r in videos)
                ),
                "median_length_min": _minutes(statistics.median(lengths)),
                "shortest_min": _minutes(min(lengths)),
                "longest_min": _minutes(max(lengths)),
                "episodes_at_longest_band": math.ceil(
                    statistics.median(lengths) / LONGEST_BAND_S
                ),
                "median_channel_subscribers": round(statistics.median(subscribers))
                if subscribers
                else None,
                "looks": dict(sorted(looks.items(), key=lambda kv: (-kv[1], kv[0]))),
                "title_words": shared_title_words(videos),
                "model_videos": [
                    _model_video(r, script_reads) for r in videos[:MODEL_VIDEOS_SHOWN]
                ],
                "not_cleared": _not_cleared(held.get((market, trope), [])),
            }
        )
    return sorted(
        cards,
        key=lambda c: (
            c["market"],
            c["evidence"] != "measured",
            -c["median_views_per_month"],
            c["trope"],
        ),
    )


def write_cards(out: Path) -> dict[str, Any]:
    rows = read_videos(out)
    if "copyable" not in (rows[0] if rows else {}):
        raise SystemExit(
            f"{out / 'videos.csv'} has no judgment columns. Run `merge`, then render the traction report again."
        )
    proposed_path = judging_dir(out) / "proposed_tropes.json"
    proposed = _read_json(proposed_path) if proposed_path.exists() else {}
    cards = build_cards(
        rows, load_vocabulary(), load_lanes(), proposed, load_script_reads(out)
    )
    path = judging_dir(out) / CARDS_FILE
    path.write_text(
        json.dumps(
            {"cards": cards, "not_cleared_tropes": not_cleared_tropes(rows)},
            ensure_ascii=False,
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "cards_file": str(path),
        "cards": [
            {
                "market": c["market"],
                "trope": c["trope"],
                "evidence": c["evidence"],
                "videos": c["videos"],
            }
            for c in cards
        ],
    }


def _filled(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check_renditions(cards: Sequence[Mapping[str, Any]], raw: Any) -> list[str]:
    """Every way ``raw`` breaks the contract for ``cards``; empty when it is valid."""
    rows = raw.get("cards") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return ['the file must be an object with a "cards" list']
    expected = [(c["market"], c["trope"]) for c in cards]
    seen = [(r.get("market"), r.get("trope")) for r in rows if isinstance(r, dict)]
    errors = [f"{m} / {t}: no rendition" for m, t in expected if (m, t) not in seen]
    errors += [
        f"{m} / {t}: not a card of this run"
        for m, t in dict.fromkeys(seen)
        if (m, t) not in expected
    ]
    errors += [
        f"{m} / {t}: written {seen.count((m, t))} times"
        for m, t in dict.fromkeys(seen)
        if seen.count((m, t)) > 1
    ]
    for row in rows:
        if not isinstance(row, dict):
            errors.append("a card is not an object")
            continue
        name = f"{row.get('market')} / {row.get('trope')}"
        beats = row.get("engine_beats")
        if (
            not isinstance(beats, list)
            or not MIN_BEATS <= len(beats) <= MAX_BEATS
            or not all(map(_filled, beats))
        ):
            errors.append(
                f"{name}: engine_beats must be {MIN_BEATS} to {MAX_BEATS} sentences"
            )
        renditions = row.get("renditions")
        if (
            not isinstance(renditions, list)
            or len(renditions) != RENDITIONS_PER_CARD
            or not all(
                isinstance(r, dict)
                and _filled(r.get("world"))
                and _filled(r.get("premise"))
                for r in renditions
            )
        ):
            errors.append(
                f"{name}: renditions must be {RENDITIONS_PER_CARD} objects, each with a world and a premise"
            )
        elif len({r["world"].strip().casefold() for r in renditions}) < len(renditions):
            errors.append(f"{name}: each rendition needs a different world")
        if not _filled(row.get("hook")):
            errors.append(f"{name}: hook is empty")
        pattern = row.get("title_pattern")
        if not (
            isinstance(pattern, dict)
            and _filled(pattern.get("native"))
            and _filled(pattern.get("meaning"))
        ):
            errors.append(f"{name}: title_pattern needs native and meaning")
        avoid = row.get("avoid")
        if not isinstance(avoid, list) or not all(map(_filled, avoid)):
            errors.append(
                f"{name}: avoid must be a list of sentences (it may be empty)"
            )
    read_cards = {
        (c["market"], c["trope"])
        for c in cards
        if any(v.get("script") for v in c["model_videos"])
    }
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = (row.get("market"), row.get("trope"))
        plan = row.get("episode_plan")
        if key not in read_cards:
            if plan:
                errors.append(
                    f"{key[0]} / {key[1]}: episode_plan needs a script read, and this card has none"
                )
            continue
        if (
            not isinstance(plan, list)
            or [t.get("take") if isinstance(t, dict) else None for t in plan]
            != list(range(1, TAKES_PER_EPISODE + 1))
            or not all(
                _filled(t.get("does")) and _filled(t.get("evidence")) for t in plan
            )
        ):
            errors.append(
                f"{key[0]} / {key[1]}: episode_plan must be takes 1 to {TAKES_PER_EPISODE} in order, "
                "each with does and evidence"
            )
    return errors


def _clock(seconds: Any) -> str:
    if seconds is None:
        return "not in the excerpt"
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _script_lines(card: Mapping[str, Any], story: Mapping[str, Any]) -> list[str]:
    """What the card's model videos do on screen, and the episode plan drawn from it."""
    read = [v for v in card["model_videos"] if v.get("script")]
    if not read:
        return []
    lines = [
        "",
        "**What the model videos do.** Read from their captions: the first ten minutes, the most replayed "
        "moments and the ending. Times are minutes and seconds from the start.",
        "",
        "| Video | Opens with | Hook | Premise clear by | Unfair moment | Turn | Voice | Characters a minute |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for v in read:
        s = v["script"]
        opening = s["opening_line"]
        lines.append(
            f"| [{_cell(v['title_meaning'])}]({v['url']}) | {_cell(opening['native'])} ({_cell(opening['meaning'])}) | "
            f"{s['hook_type']} | {_clock(s['premise_clear_by_s'])} | {_clock(s['unfair_moment_s'])} | "
            f"{_clock(s['turn_s'])} | {s['voice']} | {s['chars_per_minute']:,} |"
        )
    peaks = [
        (v, peak, line)
        for v in read
        for peak in v["script"]["peaks"]
        for line in v["script"]["peak_lines"]
        if line["start_s"] == peak["start_s"]
    ]
    if peaks:
        lines += [
            "",
            "**Most replayed moments.** 1.0 is the video's most replayed stretch.",
            "",
        ]
        lines += [
            f"- {_clock(peak['start_s'])} of {_clock(v['script']['duration_s'])}, replay {peak['replay']}: "
            f"{line['what_happens'].strip()} {line['native'].strip()} ({line['meaning'].strip()})"
            for v, peak, line in peaks
        ]
    lines += [
        "",
        f"**Episode plan, {TAKES_PER_EPISODE} takes of 15 seconds.** A starter drawn from the videos above. "
        "Their lines are evidence. Write new ones.",
        "",
        *(
            f"{t['take']}. {t['does'].strip()} *Based on: {t['evidence'].strip()}*"
            for t in story["episode_plan"]
        ),
    ]
    return lines


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def _reason_counts(not_cleared: Mapping[str, Any]) -> str:
    return "; ".join(
        f"{_count(r['videos'], 'video')}: {r['reason']}" for r in not_cleared["reasons"]
    )


def render_show_cards(
    cards: Sequence[Mapping[str, Any]],
    renditions: Sequence[Mapping[str, Any]],
    as_of: str,
    not_cleared_tropes: Sequence[Mapping[str, Any]] = (),
) -> str:
    """The show cards as Markdown: the numbers from ``cards``, the story starters from ``renditions``."""
    written = {(r["market"], r["trope"]): r for r in renditions}
    lines = [
        "# Show cards",
        "",
        f"Scan of {as_of}. One card per trope that has an original drawn video in this scan. "
        "The numbers come from `videos.csv`. The engine beats, renditions, opening and title pattern were "
        "written from titles and thumbnails, not from watching.",
        "",
        "A video is **cleared to adapt** when it is an original drawn story and a web search found no published "
        "work behind it. A video the search could not clear, or whose own script names a published work, is "
        "**not cleared**: its views are left out of the demand numbers, and each one says why.",
        "",
        f"A **measured** card has {MEASURED_MIN} or more cleared videos on {MEASURED_MIN} or more channels. "
        "An **example** card has fewer and is not evidence of demand.",
        "",
        "A rendition is a starter. Pick one, rewrite it in your own words, then start the show with the command "
        "on the card. The trope is free to reuse. The model videos' names, worlds and scenes are not.",
    ]
    for card in cards:
        story = written[card["market"], card["trope"]]
        subs = card["median_channel_subscribers"]
        looks = ", ".join(f"{look} ({n})" for look, n in card["looks"].items())
        lines += [
            "",
            f"## {card['market'].upper()}: {card['trope'].removeprefix(NEW_TROPE_PREFIX)}",
            "",
            f"**{card['evidence'].capitalize()}.** {_count(card['videos'], 'cleared video')} on "
            f"{_count(card['channels'], 'channel')}."
            + (
                " This trope is not in the vocabulary yet."
                if card["trope"].startswith(NEW_TROPE_PREFIX)
                else ""
            ),
            "",
            "| Median views a month | Median length | Median channel subscribers | Look | Lane | Language |",
            "| --- | --- | --- | --- | --- | --- |",
            f"| {card['median_views_per_month']:,} | {card['median_length_min']} min "
            f"({card['shortest_min']} to {card['longest_min']}) | {'n/a' if subs is None else f'{subs:,}'} | "
            f"{looks} | {card['lane'] or 'not set'} | {card['language']} |",
            "",
            f"**The engine.** {card['description']}",
            "",
            *(
                f"{i}. {beat.strip()}"
                for i, beat in enumerate(story["engine_beats"], 1)
            ),
            "",
            "**Renditions in a world of our own.**",
            "",
            *(
                f"- *{r['world'].strip()}.* {r['premise'].strip()}"
                for r in story["renditions"]
            ),
            "",
            f"**Opening three seconds.** {story['hook'].strip()}",
            "",
            f"**Title pattern.** {story['title_pattern']['native'].strip()} "
            f"({story['title_pattern']['meaning'].strip()})",
        ]
        if card["title_words"]:
            lines += [
                "",
                "Words shared across channels: "
                + ", ".join(
                    f"{w['word']} ({w['channels']})" for w in card["title_words"]
                )
                + ".",
            ]
        lines += [
            "",
            f"**Length.** The median video runs {card['median_length_min']} minutes. The kit's longest band is "
            f"{LONGEST_BAND_S} seconds an episode, so that is about "
            f"{_count(card['episodes_at_longest_band'], 'episode')} joined.",
            "",
            "**Model videos, for structure only.**",
            "",
            "| Video | Views a month | Length | Channel subscribers |",
            "| --- | --- | --- | --- |",
            *(
                f"| [{_cell(v['title_meaning'])}]({v['url']}) | {v['views_per_month']:,} | {v['length_min']} min | "
                f"{'n/a' if v['subscribers'] is None else format(v['subscribers'], ',')} |"
                for v in card["model_videos"]
            ),
        ]
        lines += _script_lines(card, story)
        if story["avoid"]:
            lines += [
                "",
                "**Do not reuse.**",
                "",
                *(f"- {a.strip()}" for a in story["avoid"]),
            ]
        held = card["not_cleared"]
        if held["videos"]:
            lines += [
                "",
                f"**Not cleared.** {_count(len(held['videos']), 'more video')} of this trope are left out of the "
                f"numbers above. Why: {_reason_counts(held)}.",
                "",
                *(
                    f"- [{_cell(v['title_meaning'])}]({v['url']}), {v['views_per_month']:,} a month: "
                    f"{'; '.join(v['because'])}."
                    for v in held["videos"]
                ),
            ]
        lines += [
            "",
            "**Start it.** Write `brief.md` from `docs/content-ops/templates/brief.md`, then:",
            "",
            "```bash",
            'uv run fictora-produce start --series "<your title>" --prompt @brief.md '
            f"--language {card['language']} --delivery-format landscape",
            "```",
        ]
    if not_cleared_tropes:
        lines += [
            "",
            "## Tropes with no cleared video",
            "",
            "These tropes have views, but no video of theirs was cleared to adapt, so they get no card and their "
            "views are not counted as demand. Each line says why its videos were not cleared. A video can have "
            "more than one reason.",
            "",
            "| Market | Trope | Videos | Channels | Median views a month | Why not cleared |",
            "| --- | --- | --- | --- | --- | --- |",
            *(
                f"| {e['market'].upper()} | {_cell(e['trope'].removeprefix(NEW_TROPE_PREFIX))} | {len(e['videos'])} | "
                f"{e['channels']} | {e['median_views_per_month']:,} | {_cell(_reason_counts(e))} |"
                for e in not_cleared_tropes
            ),
        ]
    return "\n".join(lines) + "\n"


def write_show_cards(out: Path) -> dict[str, Any]:
    gathered = _read_json(judging_dir(out) / CARDS_FILE)
    cards = gathered["cards"]
    path = judging_dir(out) / RENDITIONS_FILE
    raw = _read_json(path)
    errors = check_renditions(cards, raw)
    if errors:
        raise SystemExit(f"{path} is invalid:\n" + "\n".join(f"  {e}" for e in errors))
    as_of = str(_read_json(out / "run.json")["as_of"])[:10]
    target = out / SHOW_CARDS_FILE
    target.write_text(
        render_show_cards(
            cards, raw["cards"], as_of, gathered.get("not_cleared_tropes", [])
        ),
        encoding="utf-8",
    )
    return {"show_cards": str(target), "valid": True, "cards": len(cards)}


def write_batches(out: Path, top: int, size: int) -> dict[str, Any]:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        raise SystemExit(
            "The `batches` command needs Pillow. Run it as `uv run --with pillow python ...`."
        ) from None
    rows = read_videos(out)
    batches = plan_batches(rows, top, size)
    target = judging_dir(out)
    thumbs = target / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    listed = []
    for batch in batches:
        sheet_rows = (len(batch.videos) + SHEET_COLUMNS - 1) // SHEET_COLUMNS
        sheet = Image.new(
            "RGB", (SHEET_COLUMNS * THUMB_W, sheet_rows * THUMB_H), "black"
        )
        draw = ImageDraw.Draw(sheet)
        for i, video in enumerate(batch.videos):
            thumb = thumbs / f"{video['video_id']}.jpg"
            if not thumb.exists():
                urllib.request.urlretrieve(
                    f"https://i.ytimg.com/vi/{video['video_id']}/mqdefault.jpg", thumb
                )
            x, y = (i % SHEET_COLUMNS) * THUMB_W, (i // SHEET_COLUMNS) * THUMB_H
            sheet.paste(
                Image.open(thumb).convert("RGB").resize((THUMB_W, THUMB_H)), (x, y)
            )
            draw.rectangle((x, y, x + 46, y + 22), fill="yellow")
            draw.text((x + 4, y + 4), video["n"], fill="black")
        sheet_path = target / f"batch_{batch.batch_id}.jpg"
        sheet.save(sheet_path, quality=80)
        list_path = target / f"batch_{batch.batch_id}.json"
        payload = {
            "batch": batch.batch_id,
            "market": batch.market,
            "sheet": sheet_path.name,
            "videos": batch.videos,
        }
        list_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        listed.append(
            {
                "batch": batch.batch_id,
                "market": batch.market,
                "videos": len(batch.videos),
            }
        )
    planned = sum(b["videos"] for b in listed)
    return {
        "batches": listed,
        "to_judge": planned,
        "kept_videos": len(rows),
        "not_judged": len(rows) - planned,
    }


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("batches", "validate", "candidates", "merge", "cards", "render-cards"):
        cmd = sub.add_parser(name)
        cmd.add_argument(
            "--out", type=Path, required=True, help="the traction run's output folder"
        )
        if name == "batches":
            cmd.add_argument(
                "--top",
                type=int,
                default=50,
                help="videos per market, taken from the top of videos.csv",
            )
            cmd.add_argument("--size", type=int, default=25, help="videos per batch")
        if name == "validate":
            cmd.add_argument(
                "--batch", required=True, help="batch id, for example jp_01"
            )
        if name == "candidates":
            cmd.add_argument("--market", required=True)
        if name == "merge":
            cmd.add_argument(
                "--skip-ip-check",
                action="store_true",
                help="merge without the existing-work check",
            )
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "batches":
        result = write_batches(args.out, args.top, args.size)
    elif args.command == "cards":
        result = write_cards(args.out)
    elif args.command == "render-cards":
        result = write_show_cards(args.out)
    else:
        vocabulary = load_vocabulary()
        batches = load_batches(args.out)
        if args.command == "validate":
            batch = next((b for b in batches if b.batch_id == args.batch), None)
            if batch is None:
                raise SystemExit(
                    f"No batch {args.batch!r}. Batches: {', '.join(b.batch_id for b in batches)}"
                )
            judged = load_judged(args.out, batch, vocabulary)
            result = {"batch": batch.batch_id, "valid": True, "judged": len(judged)}
        elif args.command == "candidates":
            by_id = {
                v["video_id"]: v
                for b in batches
                if b.market == args.market
                for v in b.videos
            }
            judged = [
                j
                for b in batches
                if b.market == args.market
                for j in load_judged(args.out, b, vocabulary)
            ]
            result = {
                "market": args.market,
                "candidates": [
                    {
                        **by_id[str(j["video_id"])],
                        "title_meaning": j.get("title_meaning"),
                        "trope": j.get("trope"),
                        **own_words(args.out, str(j["video_id"])),
                    }
                    for j in judged
                    if j["copyable"] == "yes"
                ],
            }
        else:
            result = merge(args.out, vocabulary, args.skip_ip_check)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
