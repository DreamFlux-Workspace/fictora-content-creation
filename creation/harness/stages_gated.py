"""Episode-1 API stages with human gates — enrol and approve stay separate."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from creation.harness.http_util import (
    HOSTED_POST_OFF_HINT,
    JobFailed,
    api_error_text,
    describe_job_error,
    server_already_retried,
)
from creation import stylised_only
from creation.harness_flags import (
    HarnessFlagsRefused,
    harness_flags_refusal,
    harness_flags_text,
    require_harness_flags_support,
)
from creation.harness.video_enrol_errors import server_refused_episode_ordinal_field
from creation.desk_media_urls import drawn_cast_rows
from creation.film_spend import quote_line, read_kit_spend
from creation.harness.session import DramaApiRunSession
from creation.spine_view import board_assets, episode_id_for
from creation.opening_action import (
    DRAFT_SCHEMA,
    OpeningActionRefused,
    require_opening_action_support,
)
from creation.harness.visual_first_ep1 import (
    approve_ep1_boards,
    measure_ep1_board_exposure,
    reuse_generation_body,
)


def scene_prompt(spine: Mapping[str, Any], fallback: str) -> str:
    """Return normalized scene prompt or the desk fallback."""

    normalized = str(spine.get("scene_prompt_normalized") or "").strip()
    return normalized or fallback


#: The draft ``outline_mode`` that writes episode 1 alone; the series arc is picked at episode 2
#: (``arc --list`` / ``arc --pick``). The server default (``rolling``) would outline five episodes up front.
EP1_ALONE_OUTLINE_MODE = "arc_at_episode_two"

#: Spoken-language tags the draft contract accepts.
SPOKEN_LANGUAGES: tuple[str, ...] = ("en-US", "ja-JP", "ko-KR")


def spoken_language_tag(value: str) -> str:
    """Return the contract tag for a spoken language from the tag or its short code (``ja`` -> ``ja-JP``).

    Parameters
    ----------
    value
        ``ja-JP``, ``ja``, ``KO`` and so on.

    Returns
    -------
    str
        One of :data:`SPOKEN_LANGUAGES`.

    Raises
    ------
    ValueError
        For a language the draft contract does not take (the API would answer 422).
    """

    wanted = value.strip().replace("_", "-").casefold()
    for tag in SPOKEN_LANGUAGES:
        if wanted in (tag.casefold(), tag.split("-")[0].casefold()):
            return tag
    raise ValueError(
        f"spoken language {value!r} is not supported; use one of {', '.join(SPOKEN_LANGUAGES)}"
    )


def draft_request_body(
    *,
    prompt: str,
    preset_id: str,
    preset_version: str | None,
    band: str = "15s",
    video_lane: str | None = None,
    spoken_language: str | None = None,
    locale: str = "en-US",
    delivery_format: str | None = None,
    opening_action: str | None = None,
    harness_flags: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    """Build the ``POST /v1/prompt-video-authoring-drafts`` body: episode 1 alone, arc at episode 2.

    Parameters
    ----------
    prompt
        The approved premise.
    preset_id, preset_version
        Art style preset pin.
    band
        Season duration band.
    video_lane
        ``model_overrides.video``; pinned on the draft because row boards are decided at admission.
    spoken_language
        Language the cast speaks when not English (``ja``, ``ko`` or the contract tag).
    locale
        Draft locale.
    delivery_format
        ``letterbox`` or ``landscape`` is sent as the show's ``delivery_format``. Portrait (``None``
        or ``portrait``) sends nothing, so a portrait body and its brief hash are unchanged.
    opening_action
        How episode 1's first shot moves, in the human's words; sent as ``opening_action``.
        ``None`` sends nothing, so the body and its brief hash are unchanged.
    harness_flags
        The server's per-story harness flags, ``{name: on}`` (:mod:`creation.harness_flags`); sent as
        ``harness_flags``. ``None`` or empty sends nothing, so the body and its brief hash are unchanged.

    Returns
    -------
    dict[str, Any]
        One-episode draft body carrying ``outline_mode=arc_at_episode_two``.
    """

    body: dict[str, Any] = {
        "prompt": prompt,
        "episode_count": 1,
        "episode_video_mode": "extended",
        "art_style_preset_id": preset_id,
        "art_style_preset_version": preset_version,
        "duration_band": band,
        "locale": locale,
    }
    if video_lane:
        body["model_overrides"] = {"video": video_lane}
    if spoken_language:
        body["spoken_language"] = spoken_language_tag(spoken_language)
    if delivery_format in ("letterbox", "landscape"):
        body["delivery_format"] = delivery_format
    if opening_action:
        body["opening_action"] = opening_action
    if harness_flags:
        body["harness_flags"] = dict(sorted(harness_flags.items()))
    body["outline_mode"] = EP1_ALONE_OUTLINE_MODE
    return body


def start_draft(
    run: DramaApiRunSession,
    *,
    prompt: str,
    preset_id: str,
    preset_version: str,
    band: str = "15s",
    video_lane: str | None = None,
    spoken_language: str | None = None,
    locale: str = "en-US",
    delivery_format: str | None = None,
    opening_action: str | None = None,
    harness_flags: Mapping[str, bool] | None = None,
    deadline_seconds: float = 1800.0,
    accept_notices: Sequence[str] = (),
    desk: str = "<desk>",
    key_prefix: str | None = None,
    resume: Mapping[str, Any] | None = None,
    on_accepted: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Draft episode 1 alone (arc picked at episode 2) and poll the plan job.

    Founder rules of 1 Oct 2026 (:mod:`creation.stylised_only`): a brief that asks
    for a photoreal or live-action look pauses before anything is sent unless the
    operator acknowledged that notice; a real person is the server's call alone
    (its 409 below, Iron Pigeon 14 Oct 2026), never a kit-side guess. The first post
    never carries ``acknowledged_notices`` (an older server answers 422 to the
    unknown field); a ``409 brief_needs_creator_choice`` is answered by resending
    the same body and key with the acknowledged kinds, or pauses with the
    server's own words when one is not acknowledged.

    A retryable ``authoring_stalled`` is re-drafted (up to three tries), but only
    after the original plan job is read again: one that completed after all is
    adopted (its spine bound, nothing re-drafted), one still running is waited
    on, and only one still failed is re-drafted under a new key. Any other
    failure stops with the server's own code, message and rule details: a
    deterministic authoring failure names the rule that failed.

    Parameters
    ----------
    run
        Session (its session id owns the new spine).
    prompt, preset_id, preset_version, band, video_lane, spoken_language, locale, delivery_format
        As :func:`draft_request_body`.
    opening_action
        As :func:`draft_request_body`. Checked against the deploy's ``/openapi.json`` first: a
        server without the field stops the draft before anything is sent.
    harness_flags
        As :func:`draft_request_body`, printed before the draft and checked against
        ``/openapi.json`` the same way.
    deadline_seconds
        Plan poll cap.
    accept_notices
        Notice kinds the operator acknowledged with the creator
        (``style_not_available``, ``real_person_not_allowed``).
    desk
        Series desk, for the commands a pause prints.
    key_prefix
        Prefix of the draft's ``Idempotency-Key``. The key is
        ``<prefix>-b<brief hash>-draft``, then ``-a1``/``-a2`` for stall
        re-drafts; the brief hash is :func:`draft_brief_hash` of the request
        body, so the same brief re-run after a dead session sends the same key
        and the server hands back the same draft (L-20260926-4), while a
        changed brief (or language, band, preset, cut tempo, lane) is a new
        key and a new draft (L-20261002). ``run.prefix`` when omitted.
    resume
        A draft this desk already had accepted (``{"attempt", "key",
        "plan_job_id", "spine_id", "brief_hash"}``, as given to
        ``on_accepted``, plus ``paused`` when that draft paused for the
        creator): when it was for this very brief its plan job is read again
        and nothing is posted, the same way a stalled plan is adopted
        (L-20260922-2); a paused one shows its pause again. A record for
        another brief is dropped (logged as ``draft_dropped``) and the brief
        is drafted anew.
    on_accepted
        Called with that record right after the server accepts a draft, so the
        desk can save it before the (long) plan poll.

    Returns
    -------
    tuple[str, dict[str, Any]]
        ``(spine_id, terminal plan job)``.

    Raises
    ------
    stylised_only.BriefNoticePause
        When the brief needs a choice the operator has not acknowledged.
    """

    owed = stylised_only.unacknowledged(
        stylised_only.brief_notices(prompt), accept_notices
    )
    if owed:
        raise stylised_only.BriefNoticePause(
            stylised_only.pause_text(owed, desk=desk, preset_id=preset_id)
        )
    body = draft_request_body(
        prompt=prompt,
        preset_id=preset_id,
        preset_version=preset_version,
        band=band,
        video_lane=video_lane,
        spoken_language=spoken_language,
        locale=locale,
        delivery_format=delivery_format,
        opening_action=opening_action,
        harness_flags=harness_flags,
    )
    if opening_action:
        try:
            require_opening_action_support(run, DRAFT_SCHEMA, label="draft")
        except OpeningActionRefused as exc:
            raise SystemExit(str(exc)) from exc
    if harness_flags:
        print(
            f"Harness flags on this story's draft: {harness_flags_text(harness_flags)}"
        )
        try:
            require_harness_flags_support(run)
        except HarnessFlagsRefused as exc:
            raise SystemExit(str(exc)) from exc
    run.save("01_draft_request.json", body)

    last_plan: dict[str, Any] = {}
    draft: dict[str, Any] = {}
    brief = draft_brief_hash(body)
    base = f"{key_prefix or run.prefix}-b{brief}"
    adopted = adoptable_draft(resume, key_prefix=base, brief_hash=brief)
    if resume and adopted is None:
        # A draft saved for another brief (the creator edited it after a pause) or an
        # attempt retry-step moved past: never replay it; this brief drafts under its own key.
        run.emit(
            "draft_dropped",
            key=resume.get("key"),
            job_id=resume.get("plan_job_id"),
            note=(
                "the saved draft was for another brief; drafting this brief anew"
                if resume.get("brief_hash") != brief
                else "the saved draft was for an earlier attempt; drafting anew"
            ),
        )
    first = int(adopted["attempt"]) if adopted else 0
    for attempt in range(first, 3):
        suffix = f"-a{attempt}" if attempt else ""
        key = f"{base}-draft{suffix}"
        if adopted is not None and attempt == first:
            # An earlier step already had this draft accepted (its session died before the plan
            # finished): read that plan job again, never post a second paid draft (L-20260926-4).
            draft = {
                "plan_job_id": adopted["plan_job_id"],
                "spine_id": adopted["spine_id"],
            }
            paused = adopted.get("paused")
            run.emit(
                "draft_paused_again" if paused else "draft_adopted",
                job_id=draft["plan_job_id"],
                spine_id=draft["spine_id"],
                key=key,
                note=(
                    f"this same brief paused for the creator ({paused}); reading that plan job "
                    "to show the pause again, no new draft (edit the brief to draft again)"
                    if paused
                    else "an earlier step's draft of this same brief was accepted; reading its "
                    "plan job, no new draft"
                ),
            )
        else:
            draft = _post_draft(
                run,
                body,
                idempotency_key=key,
                accept_notices=accept_notices,
                desk=desk,
            )
            run.save(f"01_draft_accepted{suffix}.json", draft)
            if on_accepted is not None:
                on_accepted(
                    {
                        "key_prefix": base,
                        "brief_hash": brief,
                        "key": key,
                        "attempt": attempt,
                        "plan_job_id": draft.get("plan_job_id"),
                        "spine_id": draft.get("spine_id"),
                    }
                )
        plan = run.poll_job(
            draft["plan_job_id"],
            label="plan",
            video_route=False,
            deadline_seconds=deadline_seconds,
        )
        run.save(f"02_plan_terminal{suffix}.json", plan)
        if _retryable_stall(plan):
            # A stalled plan can still finish (the stall line is a clock, not the worker), and a
            # re-draft is a second paid authoring run (L-20260922-2): read the original job again,
            # adopt it if it completed, wait if it is still running, re-draft only if it is still failed.
            time.sleep(5.0)
            plan = run.poll_job(
                draft["plan_job_id"],
                label="plan",
                video_route=False,
                deadline_seconds=deadline_seconds,
            )
            run.save(f"02_plan_terminal{suffix}-recheck.json", plan)
            if plan.get("status") == "completed":
                run.emit(
                    "plan_adopted",
                    job_id=draft["plan_job_id"],
                    spine_id=draft.get("spine_id"),
                    note="the stalled plan completed after all; no re-draft",
                )
        last_plan = plan
        if plan.get("status") == "completed":
            spine_id = str(draft["spine_id"])
            run.save("03_spine.json", run.spine(spine_id))
            return spine_id, plan
        if _retryable_stall(plan) and attempt + 1 < 3:
            run.emit("plan_retry", code="authoring_stalled", attempt=attempt + 1)
            time.sleep(5.0)
            continue
        break
    raise JobFailed(f"plan {describe_job_error(last_plan)}", job=last_plan)


_DRAFT_ROUTE = "/v1/prompt-video-authoring-drafts"


def draft_brief_hash(body: Mapping[str, Any]) -> str:
    """Return a short hash of everything a draft is asked for: the brief's exact words and settings.

    The draft request body carries the prompt as sent, the language, band,
    preset pin, cut tempo and video lane, so any change the creator makes to
    one of them is a different hash, and the same brief always hashes the same.

    Parameters
    ----------
    body
        The draft request body (:func:`draft_request_body`).

    Returns
    -------
    str
        Ten lowercase hex characters.
    """

    canon = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:10]


def adoptable_draft(
    record: Mapping[str, Any] | None,
    *,
    key_prefix: str,
    brief_hash: str | None = None,
) -> dict[str, Any] | None:
    """Return a saved accepted draft that belongs to ``key_prefix`` and this brief, else ``None``.

    A record saved under another prefix (an earlier attempt that ``retry-step``
    moved past) is never adopted: that stage asked for a fresh draft. Nor is one
    saved for another brief (``brief_hash``), or one saved before the kit kept
    the brief's hash: the creator may have edited the brief since (L-20261002).

    Parameters
    ----------
    record
        What ``start_draft`` gave ``on_accepted`` on an earlier run.
    key_prefix
        The prefix this run would send the draft under.
    brief_hash
        :func:`draft_brief_hash` of this run's draft body; ``None`` skips the check.

    Returns
    -------
    dict[str, Any] | None
        The record, with a whole ``attempt`` in 0..2 and both job and spine ids.
    """

    if not record or record.get("key_prefix") != key_prefix:
        return None
    if brief_hash is not None and record.get("brief_hash") != brief_hash:
        return None
    if not record.get("plan_job_id") or not record.get("spine_id"):
        return None
    try:
        attempt = int(record.get("attempt") or 0)
    except (TypeError, ValueError):
        return None
    if not 0 <= attempt < 3:
        return None
    return {**record, "attempt": attempt}


def _post_draft(
    run: DramaApiRunSession,
    body: dict[str, Any],
    *,
    idempotency_key: str,
    accept_notices: Sequence[str],
    desk: str,
) -> dict[str, Any]:
    """POST the draft; answer a ``409 brief_needs_creator_choice`` once, or pause."""

    status, answer = run.post_optional(
        _DRAFT_ROUTE, body, idempotency_key=idempotency_key
    )
    notices = stylised_only.server_notices(answer) if status == 409 else None
    if notices is not None:
        owed = stylised_only.unacknowledged(notices, accept_notices)
        if owed or not notices:
            raise stylised_only.BriefNoticePause(
                stylised_only.pause_text(
                    owed or notices,
                    desk=desk,
                    preset_id=str(body.get("art_style_preset_id")),
                )
            )
        run.save("01_draft_notices.json", notices)
        acknowledged = {
            **body,
            "acknowledged_notices": sorted({str(n.get("kind")) for n in notices}),
        }
        status, answer = run.post_optional(
            _DRAFT_ROUTE, acknowledged, idempotency_key=idempotency_key
        )
    if 200 <= status < 300 and isinstance(answer, dict):
        return answer
    refusal = harness_flags_refusal(
        status, answer, body.get("harness_flags") or {}, api_error_text(answer)
    )
    if body.get("harness_flags") and refusal:
        raise SystemExit(refusal)
    raise SystemExit(f"HTTP {status} POST {_DRAFT_ROUTE}: {api_error_text(answer)}")


def _retryable_stall(plan: Mapping[str, Any]) -> bool:
    """A plan job that ended failed with a retryable ``authoring_stalled``."""

    error = plan.get("error") if isinstance(plan.get("error"), dict) else {}
    return (
        plan.get("status") not in {"completed", "queued", "running", None, ""}
        and _terminal_error_code(dict(plan)) == "authoring_stalled"
        and error.get("retryable") is True
        # The server already wrote it twice (L-20261001-12): never a third on our own.
        and not server_already_retried(plan)
    )


def _episode_ids_from_spine(spine: Mapping[str, Any]) -> list[str]:
    """Return ordered episode ids from a spine snapshot."""

    episode_ids: list[str] = []
    for row in spine.get("episode_summaries") or []:
        if isinstance(row, dict):
            eid = str(row.get("episode_id") or "").strip()
            if eid:
                episode_ids.append(eid)
    return episode_ids


def _terminal_error_code(terminal: dict[str, Any]) -> str | None:
    error = terminal.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        return str(code) if code else None
    return None


def _cast_plates_present(spine: dict[str, Any]) -> bool:
    """Return whether every drawn cast row has a usable portrait asset on the spine.

    Voice-only cast (``voice_only: true`` from the server) gets no plate, so
    it is not waited on; a story whose cast is all voices owes no plate.
    """

    if not any(
        isinstance(row, dict) and row.get("cast_id") for row in spine.get("cast") or []
    ):
        return False
    cast_rows = drawn_cast_rows(spine)
    assets = [row for row in (spine.get("media_assets") or []) if isinstance(row, dict)]
    ready_cast_ids: set[str] = set()
    for asset in assets:
        if asset.get("relation_type") != "cast_card" or asset.get("stale"):
            continue
        if asset.get("url"):
            relation_id = asset.get("relation_id")
            if isinstance(relation_id, str) and relation_id:
                ready_cast_ids.add(relation_id)
    for row in cast_rows:
        cast_id = str(row["cast_id"])
        if cast_id in ready_cast_ids:
            continue
        if any(
            row.get(key)
            for key in ("image_url", "portrait_url", "full_body_url", "url")
        ):
            ready_cast_ids.add(cast_id)
    return all(str(row["cast_id"]) in ready_cast_ids for row in cast_rows)


class CastEnrolment(NamedTuple):
    """The story after a cast run, that run's finished job body, and the job id its POST answered."""

    spine: dict[str, Any]
    terminal: dict[str, Any]
    job_id: str = ""


def enrol_cast(
    run: DramaApiRunSession,
    *,
    spine_id: str,
    prompt: str,
    preset_id: str,
    preset_version: str | None,
    video_lane: str | None = None,
    tag: str = "ep1",
    max_attempts: int = 5,
    key_salt: str = "",
) -> CastEnrolment:
    """Enrol cast plates and poll. Does not approve.

    Returns the story and the finished cast run's job body.

    ``key_salt`` ends the key before the attempt suffix (``-o1a2b3c4d``): the
    plates step sets it when the pictures owed differ from a first run's, so a
    rewound desk never gets an old, completed job handed back. Empty keeps the
    key as it always was.
    """

    last_terminal: dict[str, Any] = {}
    for attempt in range(max_attempts):
        spine = run.spine(spine_id)
        suffix = f"-a{attempt}" if attempt else ""
        job = run.post(
            f"/v1/spines/{spine_id}/cast/enrol",
            reuse_generation_body(
                prompt=scene_prompt(spine, prompt),
                spine=spine,
                preset_id=preset_id,
                preset_version=preset_version,
                video_lane=video_lane,
            ),
            idempotency_key=f"{run.prefix}-{tag}-cast-enrol{key_salt}{suffix}",
        )
        run.save(f"05_{tag}_cast_enrol{suffix}.json", job)
        terminal = run.poll_job(
            job["job_id"], label="cast", video_route=True, deadline_seconds=3600.0
        )
        run.save(f"06_{tag}_cast_terminal{suffix}.json", terminal)
        last_terminal = terminal
        if terminal.get("status") == "completed":
            return CastEnrolment(
                run.spine(spine_id), terminal, str(job.get("job_id") or "")
            )
        if _terminal_error_code(terminal) == "plan_media_spine_version_stale":
            recovered = run.spine(spine_id)
            if _cast_plates_present(recovered):
                run.emit(
                    "cast_recover",
                    code="plan_media_spine_version_stale",
                    note="plates on spine",
                )
                return CastEnrolment(recovered, terminal, str(job.get("job_id") or ""))
            if attempt + 1 < max_attempts:
                run.emit(
                    "cast_retry",
                    code="plan_media_spine_version_stale",
                    attempt=attempt + 1,
                )
                time.sleep(5.0)
                continue
        break
    raise SystemExit(f"cast {describe_job_error(last_terminal)}")


def approve_cast(
    run: DramaApiRunSession, *, spine_id: str, episode: int, tag: str = "ep1"
) -> dict[str, Any]:
    """Human yes on cast plates."""

    spine = run.spine(spine_id)
    approved = run.post(
        f"/v1/spines/{spine_id}/cast/approve",
        {"spine_version": spine["spine_version"], "episode_ordinal": episode},
        idempotency_key=f"{run.prefix}-{tag}-cast-approve",
    )
    run.save(f"07_{tag}_cast_approved.json", approved)
    return run.spine(spine_id)


def approve_script(
    run: DramaApiRunSession, *, spine_id: str, episode: int = 1
) -> dict[str, Any]:
    """Human yes on the lines: the whole spine at episode 1, one episode's own approve from episode 2.

    Episode 2 on is approved with ``POST /v1/spines/{id}/pilot-episodes/{n}/approve``: the
    whole-spine approve already happened at episode 1 and would leave episode N ``drafted``.

    Parameters
    ----------
    run
        Session that owns the spine.
    spine_id
        Story spine.
    episode
        Episode ordinal.

    Returns
    -------
    dict[str, Any]
        The spine after the approval.
    """

    spine = run.spine(spine_id)
    if episode >= 2:
        state = next(
            (
                str(row.get("authoring_state") or "")
                for row in spine.get("episode_summaries") or []
                if isinstance(row, dict)
                and row.get("episode_id") == episode_id_for(spine, episode)
            ),
            "",
        )
        if state != "approved":
            approved = run.post(
                f"/v1/spines/{spine_id}/pilot-episodes/{episode}/approve",
                {"spine_version": spine["spine_version"], "episode_ordinal": episode},
                idempotency_key=f"{run.prefix}-ep{episode:02d}-script-approve",
            )
            run.save(f"04_ep{episode:02d}_script_approved.json", approved)
        return run.spine(spine_id)
    if spine.get("approval_state") != "approved":
        approved = run.post(
            f"/v1/spines/{spine_id}/approve",
            {"spine_version": spine["spine_version"]},
            idempotency_key=f"{run.prefix}-script-approve",
        )
        run.save("04_spine_approved.json", approved)
    return run.spine(spine_id)


_BOARDS_JOB_PREFIX = "job_boards_"


def _require_boards_run(job: dict[str, Any], *, episode: int) -> None:
    job_id = str(job.get("job_id", ""))
    episodes_covered = job.get("episode_count")
    is_boards_run = job_id.startswith(_BOARDS_JOB_PREFIX)
    count_unknown = not isinstance(episodes_covered, int)
    if is_boards_run and (count_unknown or episodes_covered >= episode):
        return
    raise SystemExit(
        f"A film is running on this story (job {job_id}); "
        f"draw episode {episode}'s boards after it."
    )


def enrol_boards(
    run: DramaApiRunSession,
    *,
    spine_id: str,
    prompt: str,
    preset_id: str,
    preset_version: str | None,
    video_lane: str | None = None,
    tag: str = "ep1",
    episode: int = 1,
    max_attempts: int = 3,
    deadline_seconds: float = 7200.0,
    on_resume: Callable[[str], object] | None = None,
) -> dict[str, Any]:
    """Draw boards for episode ``episode`` and poll. Does not approve.

    Sends ``episode_count: N``. The server draws boards only for the episodes
    1..N that still lack them (fictora-drama #436), so episode N is drawn and
    booked alone once earlier episodes have boards; episodes written past N are
    never drawn. With 1 the server would only look at episode 1, find its boards
    drawn and refuse episode 2's enrol with 409 ``boards_already_generated``.
    A dropped connection after this episode's boards exist answers that same
    409: the boards already on the spine are kept and nothing is sent again.
    """

    last_terminal: dict[str, Any] = {}
    for attempt in range(max_attempts):
        spine = run.spine(spine_id)
        suffix = f"-a{attempt}" if attempt else ""
        try:
            job = run.post(
                f"/v1/spines/{spine_id}/boards/enrol",
                reuse_generation_body(
                    prompt=scene_prompt(spine, prompt),
                    spine=spine,
                    preset_id=preset_id,
                    preset_version=preset_version,
                    video_lane=video_lane,
                    extra={"episode_count": episode},
                ),
                idempotency_key=f"{run.prefix}-{tag}-boards-enrol{suffix}",
            )
        except SystemExit as exc:
            if "boards_already_generated" not in str(exc):
                raise
            ready = run.spine(spine_id)
            if not board_assets(ready, episode=episode):
                raise
            run.emit("boards_resume", code="boards_already_generated", episode=episode)
            if on_resume is not None:
                # Nothing was drawn or charged: the caller books nothing for these boards.
                on_resume("boards_already_generated")
            return ready
        run.save(f"08_{tag}_boards_enrol{suffix}.json", job)
        _require_boards_run(job, episode=episode)
        terminal = run.poll_job(
            job["job_id"],
            label="boards",
            video_route=True,
            deadline_seconds=deadline_seconds,
        )
        run.save(f"09_{tag}_boards_terminal{suffix}.json", terminal)
        last_terminal = terminal
        if terminal.get("status") == "completed":
            return run.spine(spine_id)
        if (
            _terminal_error_code(terminal) == "plan_media_spine_version_stale"
            and attempt + 1 < max_attempts
        ):
            run.emit(
                "boards_retry",
                code="plan_media_spine_version_stale",
                attempt=attempt + 1,
            )
            time.sleep(2.0)
            continue
        break
    raise SystemExit(f"boards {describe_job_error(last_terminal)}")


def estimate_batch(
    run: DramaApiRunSession,
    *,
    spine_id: str,
    episode: int = 1,
    reroll_take_index: int | None = None,
) -> dict[str, Any]:
    """Price what will be filmed: ``POST /v1/spines/{id}/batches/estimate`` for one episode, or one take of it.

    An arc story (episode 1 drafted alone) is estimated one episode at a time.
    With ``reroll_take_index`` the server prices that one take (fictora-drama #436).
    The answer's ``cost_estimate`` carries dated dollars (internal provider cost).
    A 400 on the selection, or a server too old to price one take (422 naming
    ``reroll_take_index``), is saved as a skip and the desk prices from its table.

    Parameters
    ----------
    run
        Session that owns the spine.
    spine_id
        Story spine.
    episode
        Episode ordinal (resolved to its API id through ``episode_summaries``).
    reroll_take_index
        One-based take to price alone; ``None`` prices the whole episode.

    Returns
    -------
    dict[str, Any]
        The estimate, or ``{..., "estimate_skipped": True}``.
    """

    spine = run.spine(spine_id)
    if not spine.get("episode_summaries"):
        raise SystemExit("spine has no episode_summaries")
    body: dict[str, Any] = {
        "spine_version": spine["spine_version"],
        "episode_ids": [episode_id_for(spine, episode)],
    }
    name = f"12_ep{episode:02d}_estimate.json"
    if reroll_take_index is not None:
        body["reroll_take_index"] = reroll_take_index
        name = f"12_ep{episode:02d}_t{reroll_take_index}_estimate.json"
    try:
        estimate = run.post(f"/v1/spines/{spine_id}/batches/estimate", body)
    except SystemExit as exc:
        msg = str(exc)
        one_take_unknown = reroll_take_index is not None and "reroll_take_index" in msg
        if (
            one_take_unknown
            or "invalid_episode_selection" in msg
            or "invalid_pilot_batch" in msg
            or "HTTP 400" in msg
        ):
            estimate = {**body, "estimate_skipped": True, "detail": msg[:800]}
            run.save(name, estimate)
            return estimate
        raise
    run.save(name, estimate)
    return estimate


#: Said, and nothing is sent, when the deployed API cannot film one episode alone.
OLD_SERVER_FILM = (
    "The deployed Drama API does not film one episode alone yet (no `episode_ordinal` on "
    "POST /v1/video-generations; fictora-drama #436). Filming episode {episode} on it would film "
    "episodes 1..{episode} again and book them. Nothing was sent and nothing was charged. "
    "Tell engineering, and film this episode once the deploy has #436."
)


def _schema_has(openapi: Any, schema_suffix: str, field: str) -> bool | None:
    """Whether an OpenAPI schema named ``*schema_suffix`` lists ``field`` (``None`` when there is no such schema)."""

    if not isinstance(openapi, dict):
        return None
    schemas = (openapi.get("components") or {}).get("schemas") or {}
    found: bool | None = None
    for name, schema in schemas.items():
        if not str(name).endswith(schema_suffix) or not isinstance(schema, dict):
            continue
        props = schema.get("properties") or {}
        if field in props:
            return True
        found = False
    return found


def server_films_one_episode(run: DramaApiRunSession) -> bool | None:
    """Ask the deployed API's OpenAPI whether ``POST /v1/video-generations`` takes ``episode_ordinal``.

    Spends nothing. ``None`` when the schema cannot be read (the request then goes
    out and an older server's 422 is turned into :data:`OLD_SERVER_FILM`).

    Parameters
    ----------
    run
        Session.

    Returns
    -------
    bool | None
        ``True`` supported, ``False`` an older deploy, ``None`` unknown.
    """

    status, body = run.get_optional("/openapi.json")
    if not 200 <= status < 300:
        run.emit("openapi_unavailable", status=status)
        return None
    return _schema_has(body, "VideoGenerationCreateRequest", "episode_ordinal")


def film_scope(
    run: DramaApiRunSession,
    *,
    episode: int,
    reroll_take_index: int | None = None,
    seed_attempt: int | None = None,
) -> dict[str, Any]:
    """Return the fields that film episode ``episode`` alone (or take K of it) on ``POST /v1/video-generations``.

    ``{"episode_count": N, "episode_ordinal": N}`` films episode N only: episodes
    1..N must be approved, and none of them before N is filmed or booked again.
    ``reroll_take_index`` + ``seed_attempt`` film one take with a fresh seed.

    An older deploy without ``episode_ordinal`` is refused here with
    :data:`OLD_SERVER_FILM` before anything is sent, except episode 1, where
    ``episode_count: 1`` already films episode 1 alone and the field is left out.

    Parameters
    ----------
    run
        Session (reads ``/openapi.json``; spends nothing).
    episode
        Episode being filmed.
    reroll_take_index
        One-based take to film alone.
    seed_attempt
        One-based compile attempt (the previous film's plus one).

    Returns
    -------
    dict[str, Any]
        Extra request fields.

    Raises
    ------
    SystemExit
        On an older deploy, for episode 2 on.
    """

    extra: dict[str, Any] = {"episode_count": episode, "episode_ordinal": episode}
    if server_films_one_episode(run) is False:
        if episode != 1:
            raise SystemExit(OLD_SERVER_FILM.format(episode=episode))
        del extra["episode_ordinal"]
        run.emit(
            "episode_ordinal_unsupported",
            note="episode 1 films alone with episode_count 1",
        )
    if reroll_take_index is not None:
        extra["reroll_take_index"] = reroll_take_index
    if seed_attempt is not None:
        extra["seed_attempt"] = seed_attempt
    return extra


#: Printed when a film is sent with ``--single-frame-start`` (tests only: the single-picture
#: opening is off by default again since 9 Oct 2026, fictora-drama #694, because it changed
#: continuing shows' art style; the flag turns it on for that one film).
SINGLE_FRAME_START_NOTE = (
    "Opening each take on a single full picture instead of the storyboard"
)

#: Printed when a film is sent with ``--no-single-frame-start`` (this film only).
SINGLE_FRAME_START_OFF_NOTE = (
    "Opening each take on the storyboard (--no-single-frame-start)"
)

#: The plain stop when the server will not take an explicit opening choice (operator only).
SINGLE_FRAME_START_REFUSED = (
    "The opening choice (--single-frame-start / --no-single-frame-start) isn't available for this "
    "show or account, so nothing was filmed or charged. Film without the flag to use the server's "
    "default opening."
)


def single_frame_start_choice(on: bool = False, off: bool = False) -> bool | None:
    """Return the opening a film asks the server for: ``True``, ``False`` or ``None`` (the default).

    Parameters
    ----------
    on
        ``--single-frame-start`` (tests only: the single-picture opening is off by default
        since 9 Oct 2026, fictora-drama #694).
    off
        ``--no-single-frame-start``: this film opens on the storyboard.

    Returns
    -------
    bool | None
        ``None`` sends no field, so the server decides (founder decision, 8 Oct 2026).

    Raises
    ------
    ValueError
        Both flags were given.
    """

    if on and off:
        raise ValueError(
            "--single-frame-start and --no-single-frame-start cannot go together; nothing was sent"
        )
    if on:
        return True
    if off:
        return False
    return None


def single_frame_start_flag(choice: bool | None) -> str:
    """Return the flag that sends ``choice`` (empty for the default)."""

    if choice is None:
        return "no opening flag"
    return "--single-frame-start" if choice else "--no-single-frame-start"


#: The plain stop when a desk would send again a film first sent with ``--reference-mode``.
#: The trial was removed (founder, 8 Oct 2026) and the server now refuses that body (422), while
#: the same key with a different body could start a second paid film. So nothing is sent.
REFERENCE_MODE_REMOVED_RESUME = (
    "This film was first sent with --reference-mode, which was removed on 8 Oct 2026; the server "
    "no longer accepts that request, and sending this film again without it under the same key "
    "could film it twice. Nothing was sent or charged. Ask engineering whether the server admitted "
    "the first send (and for its job id) before filming this take again."
)


class SingleFrameStartRefused(SystemExit):
    """The server refused ``single_frame_start``; nothing was admitted or charged."""


def video_enrol_key(prefix: str, episode: int, suffix: str = "") -> str:
    """Return the idempotency key ``step`` films episode ``episode`` under.

    Parameters
    ----------
    prefix
        The run's key prefix.
    episode
        Episode ordinal.
    suffix
        The desk's retry suffix (``retry-video --new-paid-take``), or empty.

    Returns
    -------
    str
        ``<prefix>-video`` for episode 1, ``<prefix>-epNN-video`` after, plus the suffix.
    """

    base = f"{prefix}-video" if episode == 1 else f"{prefix}-ep{episode:02d}-video"
    tail = (suffix or "").strip()
    return f"{base}{tail}" if tail else base


def _server_code(text: str) -> str | None:
    """Return the refusal code the server named, when it is one of the two this option meets."""

    for code in ("single_frame_start_operator_only", "video_generation_invalid"):
        if code in text:
            return code
    return None


def post_video_generation(
    run: DramaApiRunSession, body: dict[str, Any], *, idempotency_key: str, episode: int
) -> dict[str, Any]:
    """POST the take request and print the server's quote; an older server's refusal of ``episode_ordinal`` becomes :data:`OLD_SERVER_FILM`.

    The film goes in this one call after the human's ``--confirm-spend``: the
    server quotes it when it admits it (fictora-drama ``kit_film_spend``), and the
    quote is printed here for ``film`` and ``step`` alike.

    Parameters
    ----------
    run
        Session.
    body
        ``POST /v1/video-generations`` body.
    idempotency_key
        Key for the enrol.
    episode
        Episode being filmed (for the message).

    Returns
    -------
    dict[str, Any]
        The admitted job.
    """

    try:
        job = run.post("/v1/video-generations", body, idempotency_key=idempotency_key)
    except SystemExit as exc:
        text = str(exc.code)
        if "single_frame_start" in body and "single_frame_start" in text:
            # 403 on a creator session, 422 on a lane or run it does not apply
            # to, or an older deploy that does not know the field: one plain stop.
            code = _server_code(text)
            raise SingleFrameStartRefused(
                SINGLE_FRAME_START_REFUSED + (f" (server code: {code})" if code else "")
            ) from None
        if server_refused_episode_ordinal_field(text, request_body=body):
            raise SystemExit(
                f"{OLD_SERVER_FILM.format(episode=episode)} (server said: {text[:400]})"
            ) from None
        raise
    spend = read_kit_spend(run, str(job.get("job_id") or ""))
    print(f"[film] {quote_line(spend)}", file=sys.stderr)
    return job


def fetch_delivery_optional(
    run: DramaApiRunSession, job_id: str
) -> dict[str, Any] | None:
    """Try the hosted delivery; never raise when it is not there.

    Hosted post-production is off on the deployed API, so ``/delivery`` answers
    ``409 post_production_not_ready`` for every completed take. The raw takes
    are the product; post runs on the laptop.

    Parameters
    ----------
    run
        Session.
    job_id
        Video coordinator job id.

    Returns
    -------
    dict[str, Any] | None
        Delivery JSON (saved as ``18_delivery.json``), or ``None`` (logged).
    """

    status, body = run.get_optional(f"/v1/video-generations/{job_id}/delivery")
    if 200 <= status < 300 and isinstance(body, dict):
        run.save("18_delivery.json", body)
        return body
    run.emit(
        "delivery_unavailable",
        status=status,
        note="hosted post-production is off; the raw takes are the output",
    )
    return None


def finish_video_job(
    run: DramaApiRunSession,
    job_id: str,
    *,
    poll_deadline_seconds: float = 7200.0,
) -> dict[str, Any]:
    """Poll one enrolled video job to terminal and try the (optional) hosted delivery.

    Returns
    -------
    dict[str, Any]
        The delivery JSON, or ``{}`` when the deployment has no hosted delivery.

    Raises
    ------
    SystemExit
        When the job did not complete; the message carries the server's error code and rule.
    """

    terminal = run.poll_job(
        job_id,
        label="video",
        video_route=True,
        deadline_seconds=poll_deadline_seconds,
    )
    run.save("17_video_terminal.json", terminal)
    if terminal.get("status") != "completed":
        if _terminal_error_code(terminal) == "hosted_post_off":
            raise SystemExit(f"video stopped in hosted post: {HOSTED_POST_OFF_HINT}")
        raise SystemExit(f"video {describe_job_error(terminal)}")
    return fetch_delivery_optional(run, job_id) or {}


def delivery_for_completed_video_job(
    run: DramaApiRunSession, job_id: str
) -> dict[str, Any]:
    """Fetch the optional delivery for a video job that already reached ``completed`` (``{}`` when absent)."""

    return fetch_delivery_optional(run, job_id) or {}


def video_request_body(
    run: DramaApiRunSession,
    *,
    spine: dict[str, Any],
    prompt: str,
    preset_id: str,
    preset_version: str | None,
    caption_style: str = "house",
    api_captions: bool = False,
    video_lane: str | None = None,
    clip_duration_seconds: int = 15,
    episode: int = 1,
    reroll_take_index: int | None = None,
    seed_attempt: int | None = None,
    single_frame_start: bool | None = None,
    desk: Path | None = None,
) -> dict[str, Any]:
    """Build the ``POST /v1/video-generations`` reuse body that films episode ``episode`` alone.

    ``episode_count`` and ``episode_ordinal`` are both N (:func:`film_scope`): the
    server checks episodes 1..N are approved, films episode N only (nothing
    earlier is filmed or booked again), and pastes episode N-1's stored last
    frame into episode N's first take when the location matches.

    Parameters
    ----------
    run
        Session (reads ``/openapi.json`` once to refuse an older deploy; spends nothing).
    spine
        Spine JSON.
    prompt, preset_id, preset_version, caption_style, api_captions, video_lane, clip_duration_seconds
        Reuse-body fields.
    episode
        Episode being filmed.
    reroll_take_index, seed_attempt
        A single-take re-film with a fresh seed.
    single_frame_start
        The operator's opening choice (:func:`single_frame_start_choice`). ``None``
        (no flag) sends no field: the server's default opens each take on the
        storyboard (single picture off by default again since 9 Oct 2026,
        fictora-drama #694), and the body is exactly as before. ``True`` (``--single-frame-start``) or
        ``False`` (``--no-single-frame-start``) is sent as given.
    desk
        The series desk: an existing show's music lock (:mod:`creation.music_lock`)
        decides ``music_by_finish``. ``None`` reads only the voice mode.

    Returns
    -------
    dict[str, Any]
        ``DramaVideoGenerationCreateRequest`` JSON. On a show whose voice mode
        is ``model``, or an existing show (``desk`` created before 6 Oct 2026)
        whose music lock is ``finish``, it carries ``music_by_finish: true``:
        the takes are filmed with no music. Since 20 Oct 2026 no delivered
        video carries music on any show (the server's rule; the kit lays none).
    """

    extra = film_scope(
        run,
        episode=episode,
        reroll_take_index=reroll_take_index,
        seed_attempt=seed_attempt,
    )
    from creation.music_lock import music_by_finish_wanted
    from creation.voice_mode import show_voices

    if not show_voices(run, spine).locked or music_by_finish_wanted(desk, run, spine):
        # The server films the takes with no music (fictora-drama
        # music_by_finish; operator only). Since 20 Oct 2026 the server films
        # every show with no music; this keeps the body as it was for:
        # a model-voice show, as its episodes before option C were filmed,
        # and an existing show whose music lock is ``finish`` (fictora-drama
        # show music lock; L-20261005-2). A new show's body is as before.
        extra = {**extra, "music_by_finish": True}
    if single_frame_start is not None:
        # Only an explicit flag sends it; the server pins the run's opening at admission.
        extra = {**extra, "single_frame_start": bool(single_frame_start)}
    return reuse_generation_body(
        prompt=scene_prompt(spine, prompt),
        spine=spine,
        preset_id=preset_id,
        preset_version=preset_version,
        clip_duration_seconds=clip_duration_seconds,
        caption_style=caption_style if api_captions else None,
        api_captions=api_captions,
        video_lane=video_lane,
        extra=extra,
    )


def enrol_video(
    run: DramaApiRunSession,
    *,
    spine_id: str,
    prompt: str,
    preset_id: str,
    preset_version: str | None,
    caption_style: str = "house",
    api_captions: bool = False,
    video_lane: str | None = None,
    clip_duration_seconds: int = 15,
    video_idempotency_suffix: str = "",
    poll_deadline_seconds: float = 7200.0,
    episode: int = 1,
    seed_attempt: int | None = None,
    expected_clips: int | None = None,
    single_frame_start: bool | None = None,
) -> dict[str, Any]:
    """Film episode ``episode``'s takes and collect them raw (hosted delivery only when asked and available).

    Parameters
    ----------
    run
        Session that owns the spine.
    spine_id
        Story spine.
    prompt, preset_id, preset_version, caption_style, api_captions, video_lane, clip_duration_seconds
        As :func:`video_request_body`.
    video_idempotency_suffix
        Set once by ``retry-video --new-paid-take``.
    poll_deadline_seconds
        Poll cap.
    episode
        Episode ordinal.
    seed_attempt
        A whole-episode re-film's compile attempt (the previous plus one); ``None`` on the first film.
    expected_clips
        How many takes the episode films (the desk's takes); the clips count only when the job lists that many.
    single_frame_start
        The opening choice (:func:`video_request_body`); the caller keeps it
        per key so a resume sends the same body.

    Returns
    -------
    dict[str, Any]
        ``{"raw_scenes": {...}, "primary_clip_url": url, "delivery": {...} | None}``.
    """

    from creation.harness.raw_video import wait_for_raw_scene_clips

    if not 4 <= clip_duration_seconds <= 15:
        raise SystemExit(
            "clip_duration_seconds must be 4-15; the API rejects anything else"
        )
    spine = run.spine(spine_id)
    body = video_request_body(
        run,
        spine=spine,
        prompt=prompt,
        preset_id=preset_id,
        preset_version=preset_version,
        caption_style=caption_style,
        api_captions=api_captions,
        video_lane=video_lane,
        clip_duration_seconds=clip_duration_seconds,
        episode=episode,
        seed_attempt=seed_attempt,
        single_frame_start=single_frame_start,
    )
    run.save("16_video_request.json", body)
    idem = video_enrol_key(run.prefix, episode, video_idempotency_suffix)
    job = post_video_generation(run, body, idempotency_key=idem, episode=episode)
    run.save("16_video_enrol.json", job)
    job_id = str(job["job_id"])
    raw = wait_for_raw_scene_clips(
        run,
        job_id,
        deadline_seconds=poll_deadline_seconds,
        expected_clips=expected_clips,
    )
    delivery = (
        finish_video_job(run, job_id, poll_deadline_seconds=poll_deadline_seconds)
        if api_captions
        else None
    )
    first = raw["clips"][0]["url"] if raw.get("clips") else None
    return {"raw_scenes": raw, "primary_clip_url": first, "delivery": delivery or None}


__all__ = [
    "EP1_ALONE_OUTLINE_MODE",
    "approve_cast",
    "approve_ep1_boards",
    "approve_script",
    "delivery_for_completed_video_job",
    "draft_request_body",
    "enrol_boards",
    "enrol_cast",
    "enrol_video",
    "estimate_batch",
    "OLD_SERVER_FILM",
    "REFERENCE_MODE_REMOVED_RESUME",
    "SINGLE_FRAME_START_NOTE",
    "SINGLE_FRAME_START_OFF_NOTE",
    "SINGLE_FRAME_START_REFUSED",
    "SingleFrameStartRefused",
    "fetch_delivery_optional",
    "film_scope",
    "finish_video_job",
    "measure_ep1_board_exposure",
    "post_video_generation",
    "single_frame_start_choice",
    "single_frame_start_flag",
    "server_films_one_episode",
    "spoken_language_tag",
    "start_draft",
    "video_enrol_key",
    "video_request_body",
]
