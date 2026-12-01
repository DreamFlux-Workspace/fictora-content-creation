"""Read the scripts of the copyable videos: fetch captions and replay data, and hold each script read to them.

Titles and thumbnails say which videos are original drawn stories. They do not say what happens inside one. This
script is the contract around reading the videos themselves:

``fetch``     for the top copyable videos of each market and trope, write the captions, replay peaks and chapters
``validate``  check one script read against its video: its times, and every quoted line against the transcript
``collect``   gather every valid read into ``judging/teardown.json`` for ``merge`` and ``cards``

Files live under ``<out>/judging/teardown/``::

    <video_id>.json       the source: an excerpt of the transcript with times, the replay peaks, the chapters
    <video_id>.read.json  the script read, written by whoever read the source

The excerpt is the first ten minutes, a window around each replay peak and the last two minutes. A read may only
place a beat inside those windows.

Run::

    uv run python scripts/youtube_trope_teardown.py fetch --out <out>
    uv run python scripts/youtube_trope_teardown.py validate --out <out> --video <video_id>
    uv run python scripts/youtube_trope_teardown.py collect --out <out>

The rubric the reads follow is ``.claude/skills/youtube-trope-scan/RUBRIC.md``, section "Script read".
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

TEARDOWN_DIR = Path("judging") / "teardown"
COLLECTED_FILE = Path("judging") / "teardown.json"
MARKET_LANGUAGE = {"jp": "ja", "kr": "ko"}

HEAD_S = 600
TAIL_S = 120
PEAK_MARGIN_S = 45
PEAKS_KEPT = 3
PEAK_SKIP_S = 30
PEAK_SKIP_SHARE = 0.05
PEAK_SPACING_SHARE = 0.05
PEAK_FLOOR = 0.3
LINE_S = 8
OPENING_LINE_BY_S = 60
MIN_BEATS, MAX_BEATS = 4, 8
BATCH_SIZE = 5

HOOK_TYPES = (
    "payoff-first",
    "insult-or-threat",
    "question",
    "premise-narration",
    "mid-scene",
    "other",
)
VOICES = ("narrator", "dialogue", "mixed")
TROPE_FITS = ("yes", "partly", "no")

Download = Callable[[str, str], "tuple[dict[str, Any], Any, str] | None"]


def teardown_dir(out: Path) -> Path:
    return out / TEARDOWN_DIR


def video_id_of(url: str) -> str:
    return url.rsplit("v=", 1)[-1]


def parse_json3(raw: Any) -> list[dict[str, Any]]:
    """Caption events as ``{t, text}`` lines of about ``LINE_S`` seconds, ``t`` in whole seconds from the start."""
    lines: list[dict[str, Any]] = []
    for event in raw.get("events", []) if isinstance(raw, dict) else []:
        text = "".join(seg.get("utf8", "") for seg in event.get("segs") or []).strip()
        if not text:
            continue
        t = int(event.get("tStartMs", 0)) // 1000
        if lines and t - lines[-1]["t"] < LINE_S:
            if not lines[-1]["text"].endswith(text):
                lines[-1]["text"] += " " + text
        else:
            lines.append({"t": t, "text": text})
    return lines


def find_peaks(
    heatmap: Sequence[Mapping[str, Any]], duration_s: float
) -> list[dict[str, Any]]:
    """The most replayed stretches, in time order.

    The opening is left out: every viewer starts there, so it is high on every video. A stretch replayed less
    than ``PEAK_FLOOR`` of the video's most replayed one is noise and is left out too. Peaks sit at least
    ``PEAK_SPACING_SHARE`` of the video apart, so one long scene is not counted three times.
    """
    skip_until = max(PEAK_SKIP_S, PEAK_SKIP_SHARE * duration_s)
    spacing = PEAK_SPACING_SHARE * duration_s
    buckets = list(heatmap)
    candidates = [
        b
        for i, b in enumerate(buckets)
        if b["start_time"] >= skip_until
        and b["value"] >= PEAK_FLOOR
        and b["value"] >= (buckets[i - 1]["value"] if i else 0)
        and b["value"] >= (buckets[i + 1]["value"] if i + 1 < len(buckets) else 0)
    ]
    picked: list[Mapping[str, Any]] = []
    for bucket in sorted(candidates, key=lambda b: (-b["value"], b["start_time"])):
        if all(abs(bucket["start_time"] - p["start_time"]) >= spacing for p in picked):
            picked.append(bucket)
        if len(picked) == PEAKS_KEPT:
            break
    return [
        {
            "start_s": int(b["start_time"]),
            "end_s": int(b["end_time"]),
            "replay": round(float(b["value"]), 2),
            "at_pct": round(100 * b["start_time"] / duration_s) if duration_s else 0,
        }
        for b in sorted(picked, key=lambda b: b["start_time"])
    ]


def plan_windows(
    duration_s: int, peaks: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The stretches of the video a read may speak about, merged where they overlap, in time order."""
    wanted = [(0, min(duration_s, HEAD_S), "opening")]
    wanted += [
        (
            max(0, p["start_s"] - PEAK_MARGIN_S),
            min(duration_s, p["end_s"] + PEAK_MARGIN_S),
            "replay peak",
        )
        for p in peaks
    ]
    wanted.append((max(0, duration_s - TAIL_S), duration_s, "ending"))
    windows: list[dict[str, Any]] = []
    for start, end, why in sorted(wanted):
        if windows and start <= windows[-1]["to_s"]:
            windows[-1]["to_s"] = max(windows[-1]["to_s"], end)
            if why not in windows[-1]["why"]:
                windows[-1]["why"].append(why)
        else:
            windows.append({"from_s": start, "to_s": end, "why": [why]})
    return windows


def letters(text: str) -> str:
    """Only the letters and digits, width and case folded: how a quote is matched to the text it copies."""
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum()
    )


def build_source(
    row: Mapping[str, str], info: Mapping[str, Any], captions: Any, caption_source: str
) -> dict[str, Any]:
    """One video's source file: what a script read is written from and checked against."""
    duration = int(info.get("duration") or float(row["duration_s"]))
    lines = parse_json3(captions)
    peaks = find_peaks(info.get("heatmap") or [], duration)
    windows = plan_windows(duration, peaks)
    spoken = sum(len(letters(line["text"])) for line in lines)
    return {
        "video_id": video_id_of(row["url"]),
        "market": row["market"],
        "url": row["url"],
        "title": row["title"],
        "title_meaning": row["title_meaning"],
        "trope": row["trope"],
        "duration_s": duration,
        "caption_source": caption_source,
        "chars_per_minute": round(spoken / (duration / 60)) if duration else 0,
        "windows": windows,
        "peaks": peaks,
        "chapters": [
            {"start_s": int(c["start_time"]), "title": c.get("title", "")}
            for c in info.get("chapters") or []
        ],
        "lines": [
            line
            for line in lines
            if any(w["from_s"] <= line["t"] <= w["to_s"] for w in windows)
        ],
    }


def pick_videos(
    rows: Sequence[Mapping[str, str]], per_trope: int
) -> list[Mapping[str, str]]:
    """The copyable videos a card shows as models: the top ``per_trope`` by views per month in each market and trope."""
    by_card: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    for row in rows:
        if row.get("copyable") == "yes" and row.get("trope"):
            by_card[row["market"], row["trope"]].append(row)
    return [
        row
        for members in by_card.values()
        for row in sorted(members, key=lambda r: -float(r["views_per_month"]))[
            :per_trope
        ]
    ]


def ytdlp_download(url: str, language: str) -> tuple[dict[str, Any], Any, str] | None:
    """The video's info and its native captions, the creator's own when there are any. ``None`` without captions."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [
                "yt-dlp",
                "--no-update",
                "--skip-download",
                "--ignore-errors",
                "--no-warnings",
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                f"{language},{language}-orig",
                "--sub-format",
                "json3",
                "--write-info-json",
                "-o",
                f"{tmp}/video.%(ext)s",
                url,
            ],
            check=False,
            capture_output=True,
        )
        info_path = Path(tmp) / "video.info.json"
        if not info_path.exists():
            return None
        info = json.loads(info_path.read_text(encoding="utf-8"))
        creator = language in (info.get("subtitles") or {})
        order = (
            [language, f"{language}-orig"]
            if creator
            else [f"{language}-orig", language]
        )
        for suffix in order:
            path = Path(tmp) / f"video.{suffix}.json3"
            if path.exists():
                captions = json.loads(path.read_text(encoding="utf-8"))
                return (
                    info,
                    captions,
                    "creator" if creator and suffix == language else "auto",
                )
    return None


def read_videos(out: Path) -> list[dict[str, str]]:
    path = out / "videos.csv"
    if not path.exists():
        raise SystemExit(
            f"{path} is missing. Run the scan and the merge into this --out first."
        )
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if rows and "copyable" not in rows[0]:
        raise SystemExit(
            f"{path} has no judgment columns. Run `merge`, then render the traction report again."
        )
    return rows


def fetch(
    out: Path, per_trope: int, download: Download = ytdlp_download
) -> dict[str, Any]:
    """Write a source file for every picked video that has captions. A video already fetched is not fetched again."""
    target = teardown_dir(out)
    target.mkdir(parents=True, exist_ok=True)
    fetched, cached, no_captions = 0, 0, []
    ready: dict[str, list[str]] = defaultdict(list)
    for row in pick_videos(read_videos(out), per_trope):
        video_id = video_id_of(row["url"])
        path = target / f"{video_id}.json"
        if path.exists():
            cached += 1
        else:
            got = download(row["url"], MARKET_LANGUAGE[row["market"]])
            source = build_source(row, *got) if got else None
            if not source or not source["lines"]:
                no_captions.append(video_id)
                continue
            path.write_text(
                json.dumps(source, ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8",
            )
            fetched += 1
        ready[row["market"]].append(video_id)
    batches = [
        {
            "batch": f"{market}_{start // BATCH_SIZE + 1:02d}",
            "videos": ids[start : start + BATCH_SIZE],
        }
        for market, ids in ready.items()
        for start in range(0, len(ids), BATCH_SIZE)
    ]
    return {
        "fetched": fetched,
        "cached": cached,
        "no_captions": no_captions,
        "batches": batches,
    }


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"{path} is missing.") from None
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}") from None


def _filled(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _second(value: Any, duration_s: int) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value <= duration_s
    )


def check_read(source: Mapping[str, Any], read: Any) -> list[str]:
    """Every way ``read`` breaks the contract for ``source``; empty when it is valid."""
    if not isinstance(read, dict):
        return ["the file must be an object"]
    errors = []
    duration = source["duration_s"]
    transcript = letters(" ".join(line["text"] for line in source["lines"]))

    def quoted(where: str, entry: Any) -> None:
        if (
            not isinstance(entry, dict)
            or not _filled(entry.get("native"))
            or not _filled(entry.get("meaning"))
        ):
            errors.append(f"{where} needs native and meaning")
        elif letters(entry["native"]) not in transcript:
            errors.append(
                f"{where}: the native line is not in the transcript; copy it from `lines` exactly"
            )

    if read.get("video_id") != source["video_id"]:
        errors.append(f"video_id must be {source['video_id']}")
    opening = read.get("opening_line")
    quoted("opening_line", opening)
    if isinstance(opening, dict) and not (
        _second(opening.get("at_s"), duration) and opening["at_s"] <= OPENING_LINE_BY_S
    ):
        errors.append(
            f"opening_line.at_s must be a second within the first {OPENING_LINE_BY_S}"
        )
    for field, allowed in (
        ("hook_type", HOOK_TYPES),
        ("voice", VOICES),
        ("trope_fits", TROPE_FITS),
    ):
        if read.get(field) not in allowed:
            errors.append(
                f"{field} {read.get(field)!r} is not one of {', '.join(allowed)}"
            )
    if not _second(read.get("premise_clear_by_s"), duration):
        errors.append("premise_clear_by_s must be a second inside the video")
    for field in ("unfair_moment_s", "turn_s"):
        if read.get(field) is not None and not _second(read.get(field), duration):
            errors.append(
                f"{field} must be a second inside the video, or null when the excerpt does not show it"
            )
    unfair, turn = read.get("unfair_moment_s"), read.get("turn_s")
    if _second(unfair, duration) and _second(turn, duration) and unfair > turn:
        errors.append("unfair_moment_s comes after turn_s")

    beats = read.get("beats")
    if (
        not isinstance(beats, list)
        or not MIN_BEATS <= len(beats) <= MAX_BEATS
        or not all(
            isinstance(b, dict)
            and _second(b.get("at_s"), duration)
            and _filled(b.get("beat"))
            for b in beats
        )
    ):
        errors.append(
            f"beats must be {MIN_BEATS} to {MAX_BEATS} objects, each with at_s and beat"
        )
    else:
        times = [b["at_s"] for b in beats]
        if times != sorted(times):
            errors.append("beats must be in time order")
        errors += [
            f"beat at {t} s is outside the excerpt; a read may only place a beat inside `windows`"
            for t in times
            if not any(w["from_s"] <= t <= w["to_s"] for w in source["windows"])
        ]

    peak_lines = read.get("peak_lines")
    expected = [p["start_s"] for p in source["peaks"]]
    if not isinstance(peak_lines, list) or not all(
        isinstance(p, dict) for p in peak_lines
    ):
        errors.append("peak_lines must be a list of objects")
    else:
        seen = [p.get("start_s") for p in peak_lines]
        errors += [
            f"peak at {s} s has no peak_lines entry" for s in expected if s not in seen
        ]
        errors += [
            f"peak_lines entry at {s} s is not a peak of this video"
            for s in seen
            if s not in expected
        ]
        for entry in peak_lines:
            quoted(f"peak_lines at {entry.get('start_s')} s", entry)
            if not _filled(entry.get("what_happens")):
                errors.append(
                    f"peak_lines at {entry.get('start_s')} s needs what_happens"
                )

    if read.get("trope_fits") in ("partly", "no") and not _filled(
        read.get("trope_note")
    ):
        errors.append("trope_note must say why the trope does not fully fit")
    if not isinstance(read.get("existing_work_named", ""), str):
        errors.append(
            "existing_work_named must be a string, empty when the script names no published work"
        )
    return errors


def sources(out: Path) -> list[dict[str, Any]]:
    paths = sorted(
        p for p in teardown_dir(out).glob("*.json") if not p.name.endswith(".read.json")
    )
    return [_read_json(p) for p in paths]


def validate(out: Path, video_id: str) -> dict[str, Any]:
    target = teardown_dir(out)
    source = _read_json(target / f"{video_id}.json")
    path = target / f"{video_id}.read.json"
    errors = check_read(source, _read_json(path))
    if errors:
        raise SystemExit(f"{path} is invalid:\n" + "\n".join(f"  {e}" for e in errors))
    return {"video": video_id, "valid": True}


READ_FIELDS = (
    "opening_line",
    "hook_type",
    "premise_clear_by_s",
    "unfair_moment_s",
    "turn_s",
    "beats",
    "peak_lines",
    "voice",
    "trope_fits",
    "trope_note",
    "existing_work_named",
)
SOURCE_FIELDS = (
    "video_id",
    "market",
    "trope",
    "duration_s",
    "caption_source",
    "chars_per_minute",
    "peaks",
)


def collect(out: Path) -> dict[str, Any]:
    """Write every valid read to ``judging/teardown.json``. A missing or invalid read is reported and left out."""
    kept, left_out = [], {}
    for source in sources(out):
        path = teardown_dir(out) / f"{source['video_id']}.read.json"
        if not path.exists():
            left_out[source["video_id"]] = ["no script read"]
            continue
        read = _read_json(path)
        errors = check_read(source, read)
        if errors:
            left_out[source["video_id"]] = errors
            continue
        kept.append(
            {
                **{k: source[k] for k in SOURCE_FIELDS},
                **{k: read.get(k) for k in READ_FIELDS},
            }
        )
    (out / COLLECTED_FILE).write_text(
        json.dumps({"videos": kept}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    return {"script_reads": len(kept), "left_out": left_out}


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("fetch", "validate", "collect"):
        cmd = sub.add_parser(name)
        cmd.add_argument(
            "--out", type=Path, required=True, help="the traction run's output folder"
        )
        if name == "fetch":
            cmd.add_argument(
                "--per-trope",
                type=int,
                default=3,
                help="videos read per market and trope",
            )
        if name == "validate":
            cmd.add_argument("--video", required=True, help="video id")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "fetch":
        if not shutil.which("yt-dlp"):
            raise SystemExit("yt-dlp is not on PATH.")
        result = fetch(args.out, args.per_trope)
    elif args.command == "validate":
        result = validate(args.out, args.video)
    else:
        result = collect(args.out)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
