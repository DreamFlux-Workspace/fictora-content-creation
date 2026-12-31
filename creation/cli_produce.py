"""CLI: orchestrate episode production on a series desk."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Sequence

from creation.captions import find_ffmpeg
from creation.cli_config import (
    DEFAULT_PRESET_ID,
    DEFAULT_VIDEO_LANE,
    add_production_config_args,
    bound_preset_and_lane,
    config_from_args,
    merge_config_from_args,
)
from creation.cli_post import (
    POST_COMMANDS,
    add_caption_style_arg,
    add_post_parsers,
    add_retired_flags,
    dispatch_post,
    retired_refusal,
)
from creation.cli_text import HELP_SUFFIX, force_utf8_output, text_or_file
from creation.episode_commands import (
    EPISODE_COMMANDS,
    add_episode_parsers,
    dispatch_episode,
    run_approve_look,
)
from creation.gate_tools import POST_GATE, wrong_tool_for_gate
from creation.harness_flags import harness_flags_text
from creation.line_fit import add_line_fit_parser, dispatch_line_fit
from creation.narrator_cast import add_narrator_answer_args, interactive_ask
from creation.ops.folder import DEFAULT_RUN_PARENT
from creation.orchestrate import (
    check_cut_speed,
    approve_gate,
    bind_desk,
    published_preset_lines,
    resolve_preset,
    resolve_video_lane,
    resolve_video_quality,
    run_step,
    status_message,
)
from creation.plan_prompt import narrator_warning
from creation.production_config import load_production_config, save_production_config
from creation.production_state import ProductionState, load_production, production_path
from creation.recover import (
    RETRYABLE_STEPS,
    cancel_video_job,
    prepare_video_retry,
    retry_failed_step,
)
from creation.rules_epoch import (
    CURRENT_EPOCH,
    EPOCH_CHOICES,
    desk_rules,
    run_continuing_fixes,
    run_rules_epoch,
)
from creation.setup_check import run_setup_check
from creation.shared_spine import shared_spine_refusal
from creation.story_start import (
    ReplayRefused,
    StoryInputs,
    read_replay_source,
    start_harness_pair,
    start_new_desk,
    start_replay,
)
from creation.stylised_only import NOTICE_KINDS


def _warn_if_no_local_ffmpeg() -> None:
    """Warn at desk creation when this machine cannot burn local captions."""

    try:
        find_ffmpeg()
    except RuntimeError as exc:
        print(f"WARNING: {exc}", file=sys.stderr)


def _print_started(desk: Path, prompt: str, state: ProductionState) -> None:
    print(desk)
    _warn_if_no_local_ffmpeg()
    narration = narrator_warning(prompt, desk=desk)
    if narration:
        print(narration, file=sys.stderr)
    flags = load_production_config(desk).harness_flags
    if flags:
        print(
            f"Harness flags (sent on this story's draft): {harness_flags_text(flags)}"
        )
    print(f"bound session_id={state.session_id} phase={state.phase}")
    print("Next: uv run fictora-produce step --desk", desk)


_REPLAY_EXCLUSIVE = (
    "prompt",
    "spine_id",
    "preset_id",
    "band",
    "video_lane",
    "video_quality",
)


def _start_replay(args: argparse.Namespace) -> int:
    given = [
        f"--{name.replace('_', '-')}"
        for name in _REPLAY_EXCLUSIVE
        if getattr(args, name)
    ]
    if given:
        print(
            f"Stopped: --from-story replays the old story's own inputs; leave out {', '.join(given)}.",
            file=sys.stderr,
        )
        return 2
    try:
        source = read_replay_source(args.from_story, parent=args.parent)
    except ReplayRefused as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2
    # A --delivery-format change takes the take length of the old story's band.
    args.band = source.inputs.band
    try:
        check_cut_speed(args.cut)
    except RuntimeError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2
    config = merge_config_from_args(source.inputs.config, args)
    source = replace(source, inputs=replace(source.inputs, config=config))
    desk = start_replay(
        source,
        parent=args.parent,
        series=args.series or f"{source.title} replay",
        flags=config.harness_flags,
        out=sys.stdout,
    )
    _print_started(desk, source.inputs.prompt, load_production(desk))
    return 0


def _start_harness_pair(args: argparse.Namespace) -> int:
    try:
        source = read_replay_source(args.from_story, parent=args.parent)
    except ReplayRefused as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 2
    base, head = start_harness_pair(
        source,
        parent=args.parent,
        series=args.series or source.title,
        flag_names=args.flags,
        out=sys.stdout,
    )
    print(f"base (flags off): {base}")
    print(f"head (flags on):  {head}")
    print("Both are new stories, not drafted yet. Draft each (authoring, no filming):")
    for desk in (base, head):
        print(f"  uv run fictora-produce step --desk {shlex.quote(str(desk))}")
    print(
        "Then take both through the same gates; filming still needs the human's yes and --confirm-spend."
    )
    return 0


def _fork(args: argparse.Namespace) -> int:
    from creation.fork_story import ForkRefused, fork_desk, fork_set, parse_arms
    from creation.harness_flags import HarnessFlagsRefused, parse_harness_flags

    try:
        if args.command == "fork":
            fork_desk(
                args.desk,
                flags=parse_harness_flags(args.harness_flags),
                series=args.series,
                parent=args.parent,
            )
            return 0
        record = fork_set(
            args.desk,
            arms=parse_arms(args.arms, args.flags),
            series=args.series,
            parent=args.parent,
        )
    except (ForkRefused, HarnessFlagsRefused) as exc:
        message = str(exc)
        print(
            message if message.startswith("Stopped") else f"Stopped: {message}",
            file=sys.stderr,
        )
        return 2
    print(
        "Write episode 2 on each arm with the same --line, then step each through the same gates:"
    )
    for arm in record["arms"]:
        print(
            f"  uv run fictora-produce author --desk {shlex.quote(arm['desk'])} --episode 2 "
            '--line "…" --keep-voices'
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch fictora-produce commands."""

    force_utf8_output()

    parser = argparse.ArgumentParser(
        description="Orchestrate Drama API production on a content desk."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser(
        "start", help="Create desk + bind prompt (does not call API yet)."
    )
    start.add_argument(
        "--series",
        default=None,
        help="Desk name (with --spine-id: the story's title by default).",
    )
    start.add_argument(
        "--prompt",
        default=None,
        help=f"The premise (not with --spine-id). {HELP_SUFFIX}",
    )
    start.add_argument(
        "--spine-id",
        default=None,
        help="Attach an existing server story (e.g. one made in the app) to a new desk instead of "
        "making a new story. The owner is unchanged. Find the id with: fictora-produce stories --title T",
    )
    start.add_argument(
        "--from-story",
        default=None,
        help="Replay an old story as a NEW story: its brief, art style and version, band, video lane, "
        "language, format and desk settings. Give its desk folder or its spine id (looked for under "
        "--parent). Not with --prompt, --spine-id, --preset-id, --band or --video-lane. Spends nothing.",
    )
    start.add_argument(
        "--band", default=None, choices=("15s", "30s", "60s"), help="Default 15s."
    )
    start.add_argument(
        "--episodes",
        type=int,
        default=1,
        help="Desk episode slots (API draft plans 4 for cadence).",
    )
    start.add_argument("--parent", type=Path, default=DEFAULT_RUN_PARENT)
    start.add_argument(
        "--preset-id",
        default=None,
        help="Published art-style preset (list them: fictora-produce presets). "
        f"Checked before the desk is made. Default: {DEFAULT_PRESET_ID}.",
    )
    start.add_argument(
        "--video-lane",
        default=None,
        help="Video model for the story: any lane the server lists as available (checked before the "
        "desk is made). Default: none is sent, so the server picks the story's model; an attached "
        "story keeps its own.",
    )
    start.add_argument(
        "--video-quality",
        default=None,
        help="Video quality for the story, with --video-lane (or the server's default lane): a quality "
        "the server lists for that lane, such as full_1080p. Checked before the desk is made. "
        "Default: none is sent, so the server picks. A server that offers no quality choice refuses it.",
    )
    add_production_config_args(start)

    pair = sub.add_parser(
        "harness-pair",
        help="Replay an old story as two NEW stories for a blind eval: base with every --flag off, head "
        "with every --flag on. Makes two desks; spends nothing.",
    )
    pair.add_argument(
        "--from-story", required=True, help="The old story's desk folder or spine id."
    )
    pair.add_argument(
        "--flag",
        dest="flags",
        action="append",
        required=True,
        help="A drama-server harness flag name (repeatable).",
    )
    pair.add_argument(
        "--series",
        default=None,
        help="Desk name stem; the desks end in 'base' and 'head'. Default: the old story's title.",
    )
    pair.add_argument("--parent", type=Path, default=DEFAULT_RUN_PARENT)

    fork = sub.add_parser(
        "fork",
        help="Fork the desk's story (look, cast and episode 1 approved) into a copy with other harness "
        "flags, on a new desk that films like the source. Spends nothing; next is author --episode 2.",
    )
    fork.add_argument(
        "--desk",
        type=Path,
        required=True,
        help="The source desk (its session owns the story).",
    )
    fork.add_argument(
        "--harness-flag",
        dest="harness_flags",
        action="append",
        default=None,
        metavar="NAME=on|off",
        help="An override on the source story's flags (repeatable). None keeps the source's flags.",
    )
    fork.add_argument(
        "--series",
        required=True,
        help="The fork desk's name (part of the idempotency key).",
    )
    fork.add_argument(
        "--parent", type=Path, default=None, help="Default: the source desk's folder."
    )

    fork_arms = sub.add_parser(
        "fork-set",
        help="Fork the desk's story once per --arm (e.g. off:all-off on:all-on off2:all-off) and write "
        "api/fork-set.json with each arm's blind-eval role. Spends nothing.",
    )
    fork_arms.add_argument("--desk", type=Path, required=True, help="The source desk.")
    fork_arms.add_argument(
        "--flag",
        dest="flags",
        action="append",
        default=[],
        help="A harness flag name that all-off / all-on arms set (repeatable).",
    )
    fork_arms.add_argument(
        "--arm",
        dest="arms",
        action="append",
        required=True,
        metavar="NAME:all-off|all-on|flag=on,flag=off",
        help="One fork (repeatable). Its desk is named '<series> <NAME>'.",
    )
    fork_arms.add_argument("--series", required=True, help="Desk name stem.")
    fork_arms.add_argument(
        "--parent", type=Path, default=None, help="Default: the source desk's folder."
    )

    stories = sub.add_parser(
        "stories", help="Find server stories by title (read only, spends nothing)."
    )
    stories.add_argument("--title", default=None)
    detach = sub.add_parser(
        "detach",
        help="Take an attached desk off its story (the story and its owner are unchanged).",
    )
    detach.add_argument("--desk", type=Path, required=True)

    bind = sub.add_parser("bind", help="Bind API orchestration to an existing desk.")
    bind.add_argument("--desk", type=Path, required=True)
    bind.add_argument("--prompt", required=True, help=f"The premise. {HELP_SUFFIX}")
    bind.add_argument(
        "--preset-id",
        default=None,
        help="Published art-style preset (list them: fictora-produce presets). "
        "Default: the desk's saved preset (modern-dark-fantasy on a desk never bound).",
    )
    bind.add_argument(
        "--video-lane",
        default=None,
        help="Video lane for a new story: any lane the server lists as available. Default: the "
        "desk's saved lane (on a desk never bound, none: the server picks). A story that already "
        "exists films on the lane the server holds for it.",
    )
    bind.add_argument("--episode", type=int, default=1)
    add_production_config_args(bind)

    sub.add_parser(
        "presets",
        help="List the published art-style presets (id, version, name) for --preset-id. Spends nothing.",
    )

    cfg_show = sub.add_parser(
        "config", help="Print merged production.config.json for a desk."
    )
    cfg_show.add_argument("--desk", type=Path, required=True)

    epoch = sub.add_parser(
        "rules-epoch",
        help="Which rules the desk runs under (free): desks created before 6 Oct 2026 keep their original "
        "behaviour (legacy); new desks get the current rules. Without --set it prints the value and why.",
    )
    epoch.add_argument("--desk", type=Path, required=True)
    epoch.add_argument(
        "--set",
        dest="set_to",
        default=None,
        choices=EPOCH_CHOICES,
        help="Store it in production.config.json: legacy (keep the original behaviour) or "
        f"{CURRENT_EPOCH} (opt the desk in to the current rules). Only on the human's say-so.",
    )

    continuing = sub.add_parser(
        "continuing-fixes",
        help="Turn the Group B fixes on for a desk created before 6 Oct 2026, from its next unstarted "
        "episode on (free; founder decision 7 Oct 2026). Dry run unless --apply.",
    )
    continuing.add_argument("--desk", type=Path, required=True)
    continuing.add_argument(
        "--from-episode",
        dest="from_episode",
        type=int,
        default=None,
        help="The server spine's continuing_fixes_from_episode, to stay in step (the later of it and the desk's wins).",
    )
    continuing.add_argument(
        "--apply",
        action="store_true",
        help="Write it (only on the founder's sign-off).",
    )

    sub.add_parser("status", help="Show production phase.").add_argument(
        "--desk", type=Path, required=True
    )

    step = sub.add_parser(
        "step", help="Run the next automated API step (one enrol block per call)."
    )
    step.add_argument("--desk", type=Path, required=True)
    step.add_argument(
        "--confirm-spend",
        action="store_true",
        help="After estimate gate, confirm spend and film the take.",
    )
    opening = step.add_mutually_exclusive_group()
    opening.add_argument(
        "--single-frame-start",
        action="store_true",
        help="Tests only: open each take on a single full picture instead of the storyboard (off by "
        "default since 9 Oct 2026, fictora-drama #694: it changed continuing shows' art style). "
        "Goes with --confirm-spend; a resumed step keeps what the film was first sent with.",
    )
    opening.add_argument(
        "--no-single-frame-start",
        action="store_true",
        help="This film only (operator): open each take on the storyboard, said explicitly (the same as "
        "no flag since 9 Oct 2026). Goes with --confirm-spend; a resumed step keeps what the film was first sent with.",
    )
    step.add_argument(
        "--accept-notice",
        action="append",
        default=[],
        choices=NOTICE_KINDS,
        help="Draft only: the creator saw this brief notice and chose to go on "
        "(style_not_available after picking a stylised preset; real_person_not_allowed to let the "
        "writer make an original character). Repeat for both.",
    )
    step.add_argument(
        "--keep-preset-look",
        action="store_true",
        help="Plates of a new show: the human says the preset's look is the one, so no art style pick "
        "(`look-options`) first.",
    )
    add_narrator_answer_args(step)

    pitch = sub.add_parser(
        "pitch",
        help="The episode's pitch card (free): the server's card of the written script (shots, lines, faces, "
        "world rules), printed. The server draws no boards and films nothing for the episode until the card has "
        'the human\'s yes (`approve --gate pitch`). `--change "..."` records a change the human asked for.',
    )
    pitch.add_argument("--desk", type=Path, required=True)
    pitch.add_argument(
        "--episode",
        type=int,
        default=None,
        help="Episode ordinal (default: the desk's current episode).",
    )
    pitch.add_argument(
        "--change",
        default=None,
        help="A change the human asked for on the card they saw (recorded on the server; make it with "
        "`line`, `edit` or `rewrite`).",
    )
    pitch.add_argument(
        "--file",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )

    ap = sub.add_parser(
        "approve",
        help="Human yes on the pitch, look, plates, script, or board (the desk's current episode; "
        "`--episode N` for an earlier episode's board). "
        "The episode-is-final yes is `fictora-ops approve --gate post`.",
    )
    ap.add_argument("--desk", type=Path, required=True)
    ap.add_argument(
        "--gate",
        required=True,
        # "post" is accepted only to say where it lives (Long Shadow, L-20261014-18).
        choices=("pitch", "look", "plates", "script", "board", POST_GATE),
    )
    ap.add_argument(
        "--episode",
        type=int,
        default=None,
        help="Pitch or board: the episode whose card or boards the human said yes to "
        "(default: the desk's current episode). Board: an earlier episode's redrawn boards on a desk "
        "written ahead; $0, the phase is kept. Sent to the server, free.",
    )
    ap.add_argument(
        "--path",
        type=Path,
        default=None,
        help="Board file reviewed, one-take episodes only (default: each take's newest board). "
        "Look: the look-frame-vN file chosen (default: the newest).",
    )
    ap.add_argument(
        "--url",
        default=None,
        help="Look only: the chosen frame's public https URL (default: the chosen look-frame's image_url).",
    )
    ap.add_argument(
        "--again",
        action="store_true",
        help="Plates or board: send the approval again on the story's current version. Plates: outside "
        "wait_plates (after a cast_not_approved refusal; same plates, $0, draws nothing), then retry-step. "
        "Board: a board redrawn after its yes on a desk past the board gate (a board approve outside "
        "wait_board does this too); $0, the phase is kept.",
    )
    ap.add_argument(
        "--accept-dim",
        action="store_true",
        help="Ignored by the API: board brightness is information only, never a block.",
    )

    cancel = sub.add_parser(
        "cancel-job", help="Cancel a stuck video or coordinator job."
    )
    cancel.add_argument("--desk", type=Path, required=True)
    cancel.add_argument("--job-id", required=True)

    retry = sub.add_parser(
        "retry-video",
        help="One new paid take after a human yes. Refuses a second retry.",
    )
    retry.add_argument("--desk", type=Path, required=True)
    retry.add_argument("--job-id", default=None)
    retry.add_argument(
        "--new-paid-take",
        action="store_true",
        help="Required. Confirms this enrol is a new paid take, not a stuck-job retry.",
    )

    retry_step = sub.add_parser(
        "retry-step",
        help="After a failed step (phase=failed): put the failed stage back with a fresh key. Sends nothing.",
    )
    retry_step.add_argument("--desk", type=Path, required=True)
    retry_step.add_argument(
        "--cause", default=None, help="Why it should work now (run notes)."
    )
    retry_step.add_argument(
        "--phase",
        default=None,
        choices=tuple(RETRYABLE_STEPS),
        help="The stage that failed, only when the desk cannot tell.",
    )

    cap = sub.add_parser(
        "caption",
        help="On the server: burn the show's captions on a delivered episode that has none (the server "
        "transcribes the cut, burns them and delivers the new cut in place of the old one). --retime re-times "
        "mistimed captions instead (core team). Nothing is burned on this laptop; a plain finish downloads it.",
    )
    cap.add_argument("--desk", type=Path, required=True)
    cap.add_argument("--episode", type=int, default=None)
    cap.add_argument(
        "--take", dest="take_file", type=Path, default=None, help=argparse.SUPPRESS
    )
    add_retired_flags(cap, "caption")
    add_caption_style_arg(cap)
    cap.add_argument(
        "--retime",
        action="store_true",
        help="Join the episode again from its takes with freshly timed captions (core-team token only).",
    )

    switch = sub.add_parser(
        "music-switch",
        help="Admins only: where episode music is on, kept on the server. status shows it and who changed it; "
        "on turns it on for everyone; off turns it off; canary ENTRY ... turns it on for those entries only, where an entry is "
        "an account id, owner:<session id> (every story that desk session owns) or spine:<story id> (one story). "
        "Every server picks a change up within half a minute. Free. Exit 0 = shown or changed; exit 2 = not.",
    )
    switch.add_argument("action", choices=("status", "on", "off", "canary"))
    switch.add_argument(
        "accounts",
        nargs="*",
        metavar="ENTRY",
        help="With canary: who gets music. An account id, owner:<session id> or spine:<story id>.",
    )
    switch.add_argument(
        "--as", dest="email", required=True, metavar="EMAIL", help="Your admin email."
    )

    video_model = sub.add_parser(
        "video-model",
        help="Change the video model or video quality of a story. With no --to or --quality it lists what this "
        "story can choose now, with the server's notes and prices. With one, the server first says what the change "
        "means; if it has anything to tell you (a price, a warning) nothing changes until you run it again with --yes. "
        "New takes and episodes use the new choice; takes already made stay as they are. Free. "
        "Exit 0 = done or listed; exit 2 = refused or not changed.",
    )
    video_model.add_argument(
        "--desk",
        type=Path,
        required=True,
        help="The desk whose story moves. Its session must own the story (a desk made with start or bind).",
    )
    video_model.add_argument(
        "--to",
        default=None,
        help="The video model to move to: one the list shows (use its video_model name). "
        "wan-3-0 still works on an older server.",
    )
    video_model.add_argument(
        "--quality",
        default=None,
        help="The video quality to use, as the list shows it (for example standard or full_1080p).",
    )
    video_model.add_argument(
        "--yes",
        action="store_true",
        help="Say yes to the notice or price the server shows before the change.",
    )

    sub.add_parser(
        "setup-check",
        help="Is this laptop ready? API token set and accepted, ffmpeg/ffprobe with libass and the kit's filters, "
        "Python, uv. Exit 1 on any ✗. Spends nothing.",
    )

    add_post_parsers(sub)
    add_episode_parsers(sub)
    add_line_fit_parser(sub)

    for command_parser in sub.choices.values():
        command_parser.add_argument(
            "--shared-spine-ok",
            action="store_true",
            help="Run even though another desk names this desk's story (spine_id): both desks change.",
        )

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "approve" and args.gate == POST_GATE:
        print(wrong_tool_for_gate(args), file=sys.stderr)
        return 2
    desk_arg = getattr(args, "desk", None)
    if isinstance(desk_arg, Path) and not args.shared_spine_ok:
        refused = shared_spine_refusal(
            args.command,
            desk_arg,
            sends=args.command in ("music-note", "rescore-music")
            and bool(getattr(args, "yes", False)),
        )
        if refused:
            print(refused, file=sys.stderr)
            return 2
    # Desks created before 6 Oct 2026 keep their original behaviour for the whole command.
    episode_arg = getattr(args, "episode", None)
    with desk_rules(
        desk_arg if isinstance(desk_arg, Path) else None,
        episode_arg
        if isinstance(episode_arg, int) and not isinstance(episode_arg, bool)
        else None,
    ):
        return _run_command(args)


def _desk_episode(desk: Path) -> int:
    """The desk's current episode (1 on a desk with no production state yet)."""

    from creation.production_state import load_production

    try:
        return load_production(desk.expanduser().resolve()).episode_ordinal
    except (FileNotFoundError, ValueError, KeyError):
        return 1


def _run_command(args: argparse.Namespace) -> int:
    """Run one parsed command (under its desk's rules, :func:`creation.rules_epoch.desk_rules`)."""

    if args.command == "setup-check":
        return run_setup_check()
    if args.command == "video-model":
        from creation.video_model import run_video_model

        return run_video_model(args.desk, args.to, quality=args.quality, yes=args.yes)
    if args.command == "music-switch":
        from creation.music_switch import run_music_switch

        return run_music_switch(args.action, args.accounts, email=args.email)
    if args.command == "continuing-fixes":
        try:
            run_continuing_fixes(
                args.desk, from_episode=args.from_episode, apply=args.apply
            )
        except (ValueError, FileNotFoundError) as exc:
            print(exc, file=sys.stderr)
            return 2
        return 0
    if args.command == "rules-epoch":
        try:
            run_rules_epoch(args.desk, set_to=args.set_to)
        except (ValueError, FileNotFoundError) as exc:
            print(exc, file=sys.stderr)
            return 2
        return 0
    if args.command == "line-fit":
        return dispatch_line_fit(args)
    if args.command in EPISODE_COMMANDS:
        try:
            return dispatch_episode(args)
        except (RuntimeError, ValueError, FileNotFoundError, PermissionError) as exc:
            print(exc, file=sys.stderr)
            return 2

    try:
        if args.command in POST_COMMANDS:
            return dispatch_post(args)
        if args.command == "presets":
            for line in published_preset_lines():
                print(line)
            print("Use one with: fictora-produce start … --preset-id ID")
            return 0
        if args.command == "stories":
            from creation.attach_story import stories_command

            return stories_command(args.title)
        if args.command == "detach":
            from creation.attach_story import detach_story

            return detach_story(args.desk)
        if args.command == "start" and args.spine_id:
            from creation.attach_story import AttachRefused, attach_story

            if args.video_quality:
                print(
                    "Stopped: --video-quality is for a new story; change an existing one with video-model.",
                    file=sys.stderr,
                )
                return 2
            if args.cut:
                print(
                    "Stopped: --cut is for a new story; switch a finished episode with cut-speed.",
                    file=sys.stderr,
                )
                return 2
            if args.prompt:
                print(
                    "Stopped: --spine-id attaches an existing story; leave out --prompt.",
                    file=sys.stderr,
                )
                return 2
            try:
                attach_story(
                    args.spine_id,
                    parent=args.parent,
                    series=args.series,
                    video_lane=resolve_video_lane(args.video_lane),
                )
            except (AttachRefused, RuntimeError) as exc:
                print(f"Stopped: {exc}", file=sys.stderr)
                return 2
            return 0
        if args.command in ("fork", "fork-set"):
            return _fork(args)
        if args.command == "start" and args.from_story:
            return _start_replay(args)
        if args.command == "harness-pair":
            return _start_harness_pair(args)
        if args.command == "start":
            if not args.series or not args.prompt:
                print(
                    "Stopped: start needs --series and --prompt (or --spine-id to attach a story, "
                    "or --from-story to replay one).",
                    file=sys.stderr,
                )
                return 2
            # --band defaults to None only so --from-story can tell it was typed.
            args.band = args.band or "15s"
            config = config_from_args(args)  # refused before the desk is made
            prompt = text_or_file(args.prompt, flag="--prompt")
            # Check the preset before anything lands on disk: a wrong id used to leave a
            # half-made desk that the next start refused (L-20260930-13).
            preset = resolve_preset(args.preset_id or DEFAULT_PRESET_ID)
            video_lane = resolve_video_lane(args.video_lane) or DEFAULT_VIDEO_LANE
            video_quality = resolve_video_quality(args.video_quality, args.video_lane)
            check_cut_speed(args.cut)
            desk, state = start_new_desk(
                args.parent,
                args.series,
                StoryInputs(
                    prompt=prompt,
                    preset=preset,
                    band=args.band,
                    video_lane=video_lane,
                    config=config,
                    video_quality=video_quality,
                ),
                episodes=args.episodes,
                prompt_arg=args.prompt,
            )
            _print_started(desk, prompt, state)
            return 0
        if args.command == "bind":
            prompt = text_or_file(args.prompt, flag="--prompt")
            desk_state = (
                load_production(args.desk)
                if production_path(args.desk).is_file()
                else None
            )
            if args.cut and desk_state and desk_state.spine_id:
                print(
                    "Stopped: this desk's story is already drafted, so --cut here would change nothing. "
                    "Switch a finished episode with cut-speed. Nothing was changed.",
                    file=sys.stderr,
                )
                return 2
            session_id = desk_state.session_id if desk_state else None
            resolve_video_lane(args.video_lane, session_id)
            check_cut_speed(args.cut, session_id)
            preset_id, video_lane = bound_preset_and_lane(
                args.desk, preset_id=args.preset_id, video_lane=args.video_lane
            )
            state = bind_desk(
                args.desk,
                prompt=prompt,
                preset_id=preset_id,
                video_lane=video_lane,
                episode_ordinal=args.episode,
            )
            # Re-binding keeps the desk's saved settings (language, voice mode,
            # caption style, tempo, format, rules epoch, ...); only flags given
            # here replace them (L-20261008-2).
            bound = merge_config_from_args(load_production_config(args.desk), args)
            save_production_config(args.desk, bound)
            print(f"bound session_id={state.session_id} phase={state.phase}")
            narration = narrator_warning(prompt, desk=args.desk)
            if narration:
                print(narration, file=sys.stderr)
            return 0
        if args.command == "config":
            print(json.dumps(asdict(load_production_config(args.desk)), indent=2))
            return 0
        if args.command == "status":
            print(status_message(args.desk))
            return 0
        if args.command == "step":
            result = run_step(
                args.desk,
                confirm_spend=args.confirm_spend,
                accept_notices=args.accept_notice,
                narrator_heard_only=args.narrator_heard_only,
                narrator_on_screen=args.narrator_on_screen,
                ask=interactive_ask(),
                single_frame_start=args.single_frame_start,
                no_single_frame_start=args.no_single_frame_start,
                keep_preset_look=args.keep_preset_look,
            )
            print(result.message)
            for path in result.paths:
                print(f"  file: {path}")
            return 0
        if args.command == "pitch":
            from creation.pitch_card import PitchError, run_pitch

            if args.file is not None:
                print(
                    "The desk pitch file is gone: the pitch card is the server's card of the written script. "
                    "Write the idea into the brief, draft the script, then `fictora-produce pitch --desk D "
                    "--episode N` shows the card to approve.",
                    file=sys.stderr,
                )
                return 2
            try:
                return run_pitch(
                    args.desk,
                    episode=args.episode or _desk_episode(args.desk),
                    change=args.change,
                )
            except PitchError as exc:
                print(exc, file=sys.stderr)
                return 2
        if (
            args.command == "approve"
            and args.episode is not None
            and args.gate not in ("pitch", "board")
        ):
            raise ValueError("--episode is for --gate pitch or --gate board")
        if args.command == "approve" and args.gate == "pitch":
            from creation.pitch_card import PitchError, run_approve_pitch

            try:
                run_approve_pitch(
                    args.desk, episode=args.episode or _desk_episode(args.desk)
                )
            except PitchError as exc:
                print(exc, file=sys.stderr)
                return 2
            return 0
        if (
            args.command == "approve"
            and args.again
            and args.gate not in ("plates", "board")
        ):
            raise ValueError("--again is for --gate plates or --gate board")
        if args.command == "approve" and args.gate == "look":
            run_approve_look(args.desk, url=args.url, path=args.path)
            return 0
        if args.command == "approve":
            if args.url is not None:
                raise ValueError("--url is for --gate look only")
            print(
                f"[approve] Checking the server for the {args.gate} gate…",
                file=sys.stderr,
                flush=True,
            )
            result = approve_gate(
                args.desk,
                gate=args.gate,
                path=args.path,
                accept_dim=True if args.accept_dim else None,
                again=args.again,
                episode=args.episode,
            )
            print(result.message)
            return 0
        if args.command == "caption":
            from creation.captions import resolve_caption_style

            old = list(args.laptop_only or [])
            if old:
                print(retired_refusal("caption", old), file=sys.stderr)
                return 2
            if args.take_file is not None:
                print(
                    "Stopped: caption is made on the server now and edits no file: drop --take and name the "
                    "episode with --episode N. The server captions the whole delivered episode. Nothing was "
                    "changed or charged.",
                    file=sys.stderr,
                )
                return 2
            if args.episode is None:
                print(
                    "Stopped: caption is made on the server for a whole episode: add --episode N. "
                    "Nothing was changed or charged.",
                    file=sys.stderr,
                )
                return 2
            from creation.post.episode_caption import run_caption

            style, style_note = resolve_caption_style(
                args.desk.expanduser().resolve(), args.caption_style
            )
            if style_note:
                print(f"note: {style_note}")
            return run_caption(
                args.desk,
                episode=args.episode,
                style=style,
                retime=args.retime,
                out=sys.stdout,
            )
        if args.command == "cancel-job":
            payload, lines = cancel_video_job(args.desk, args.job_id)
            print(payload)
            for line in lines:
                print(line)
            return 0
        if args.command == "retry-step":
            retried = retry_failed_step(args.desk, cause=args.cause, phase=args.phase)
            how = " (read from the saved error)" if retried.inferred else ""
            print(f"phase={retried.phase}{how} key_prefix={retried.key_prefix}")
            print(f"Will re-run {retried.cost}.")
            print(f"Backup: {retried.backup}")
            print("Next: fictora-produce step --desk …")
            return 0
        if args.command == "retry-video":
            if not args.new_paid_take:
                print(
                    "Refused. retry-video starts a new paid take and another ffmpeg job on Railway.",
                    file=sys.stderr,
                )
                print(
                    "Pass --new-paid-take only after a human yes for a new take.",
                    file=sys.stderr,
                )
                return 2
            suffix = prepare_video_retry(args.desk, job_id=args.job_id)
            print(f"phase=ready_video suffix={suffix}")
            print(
                "Hosted post-production is off: after the take lands, run `fictora-produce finish --desk …`."
            )
            print("Next: uv run fictora-produce step --desk … --confirm-spend")
            return 0
    except (
        RuntimeError,
        ValueError,
        FileNotFoundError,
        FileExistsError,
        PermissionError,
        subprocess.CalledProcessError,
    ) as exc:
        print(exc, file=sys.stderr)
        return 2
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
