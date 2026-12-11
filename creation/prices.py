"""Dated provider prices the desk books spend with (a take, a still) and the envelopes it warns at.

These are provider costs, copied from the product's one dated price table
(fictora-drama ``prices.py``, #408/#420) with their sources and check dates. The
server's ``POST /v1/spines/{id}/batches/estimate`` returns the same figures as
``cost_estimate``; the desk prefers that answer and uses this table only when
the server sends no dollars, and to book a filmed take from its take facts.

Which endpoint a ``minimax-h3`` take films on is the server's choice, not the
pin's: the server films H3 Max Turbo image-to-video by default and H3 Max
reference-to-video only when engineering switches the deploy to it (fictora-drama
44298f94, 2026-09-28). So the desk prices the endpoint the server names (the
estimate's ``cost_estimate.video_endpoint_id``, a take's ``take_facts.endpoint_id``)
and falls back to the server's default, Turbo, only when no answer has named one.

A lane without a verified price is ``None``: never guessed.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Final

H3_MAX_R2V_ENDPOINT: Final = "minimax/h3-max/reference-to-video"
"""H3 Max reference-to-video: an engineering-side switch on the deploy, never the desk's pick."""
H3_MAX_TURBO_I2V_ENDPOINT: Final = "minimax/h3-max-turbo/image-to-video"
"""H3 Max Turbo image-to-video: what ``minimax-h3`` takes film on by default (fictora-drama 44298f94)."""
H3_RESOLUTION: Final = "768P"
#: Turbo films at least this long: a shorter take is compiled (and billed) at five seconds.
H3_TURBO_MIN_SECONDS: Final = 5

#: H3 Max reference-to-video per rendered second, by resolution. Source:
#: https://fal.ai/models/minimax/h3-max/reference-to-video (checked 2026-09-26). No promotion.
H3_MAX_R2V_USD_PER_SECOND: Final[dict[str, Decimal]] = {
    "480P": Decimal("0.05"),
    "768P": Decimal("0.08"),
    "1080P": Decimal("0.16"),
}
#: Reference images an R2V take carries free, and the charge for each square one past them (same page, same day).
H3_MAX_R2V_INCLUDED_REFERENCE_IMAGES: Final = 4
H3_MAX_R2V_EXTRA_REFERENCE_IMAGE_USD: Final = Decimal("0.02048")
#: The most reference images one H3 take sends: the board, then cast plates.
H3_MAX_REFERENCE_IMAGES: Final = 9

#: H3 Max Turbo image-to-video at 768P: $0.02/s through 2026-09-30 (fal promo), $0.04/s from 2026-10-01.
#: Source: https://fal.ai/models/minimax/h3-max-turbo/image-to-video (checked 2026-09-25).
H3_TURBO_PROMO_USD_PER_SECOND: Final = Decimal("0.02")
H3_TURBO_PROMO_LAST_DAY: Final = date(2026, 9, 30)
H3_TURBO_USD_PER_SECOND: Final = Decimal("0.04")

WAN_3_0_FAL_ENDPOINT: Final = "alibaba/wan-3.0/reference-to-video"
"""Wan 3.0 reference-to-video on fal, as the server names it in its estimate and take facts."""
#: Source: https://fal.ai/models/alibaba/wan-3.0/reference-to-video
WAN_3_0_FAL_USD_PER_SECOND: Final[dict[str, Decimal]] = {
    "480P": Decimal("0.05"),
    "720P": Decimal("0.10"),
}

HAPPYWAN_FAL_ENDPOINTS: Final = (
    "alibaba/happy-wan/reference-to-video",
    "alibaba/happy-wan/text-to-video",
)
"""HappyWan on fal, as the server names it in its estimate and take facts."""
#: HappyWan on fal per rendered second, by resolution (list price).
HAPPYWAN_FAL_USD_PER_SECOND: Final[dict[str, Decimal]] = {
    "480P": Decimal("0.05"),
    "720P": Decimal("0.10"),
}

#: The clock fal bills on: its dated rates ("the discount ends September 30") are read on San Francisco
#: time. Evidence (fictora-drama #534): at 09:09 UTC on 2026-10-01 fal's own pricing API still returned
#: the Turbo promo rate, so the promo ended at 2026-10-01T07:00Z, not at UTC or IST midnight. A fixed
#: offset (Pacific Daylight Time, in force on the 2026-09-30 boundary) mirrors the server's
#: ``prices.FAL_BILLING_TIMEZONE``; a boundary in Pacific Standard Time (from 2026-11-01) needs UTC-8.
FAL_BILLING_TIMEZONE: Final = timezone(timedelta(hours=-7), "PDT")


def now_utc() -> datetime:
    """Return this moment, timezone-aware (one seam for tests)."""

    return datetime.now(timezone.utc)


def fal_billing_day(instant: datetime | None = None) -> date:
    """Return the day fal bills work started at ``instant`` on (default: now).

    The desk's own calendar day is the wrong clock: in India it turns over
    12.5 hours before fal's, so on a rate-change day the kit priced the
    regular rate all morning while fal (and the server) still billed the
    promo, and warned that the server was stale (L-20261001-7 follow-up).

    Parameters
    ----------
    instant
        Timezone-aware moment; ``None`` means now.

    Returns
    -------
    date
        The calendar day at that moment on fal's clock.

    Raises
    ------
    ValueError
        When ``instant`` is naive: it names no moment.
    """

    moment = instant if instant is not None else now_utc()
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("fal_billing_day needs a timezone-aware instant")
    return moment.astimezone(FAL_BILLING_TIMEZONE).date()


#: One cast plate or one storyboard board (the product's own still price since #404).
STILL_USD: Final = Decimal("0.30")

#: What each lane pin films on when no server answer has named the endpoint yet:
#: ``model_overrides.video`` -> (endpoint, resolution). The server's default, never R2V.
LANE_DEFAULT_ENDPOINTS: Final[dict[str, tuple[str, str]]] = {
    "minimax-h3": (H3_MAX_TURBO_I2V_ENDPOINT, H3_RESOLUTION)
}

LANE_LABELS: Final[dict[str, str]] = {
    H3_MAX_R2V_ENDPOINT: "H3 Max R2V",
    H3_MAX_TURBO_I2V_ENDPOINT: "H3 Max Turbo",
    WAN_3_0_FAL_ENDPOINT: "Wan 3.0",
    **{endpoint: "HappyWan" for endpoint in HAPPYWAN_FAL_ENDPOINTS},
}

LANE_NAMES: Final[dict[str, str]] = {
    "minimax-h3": "H3 Max Turbo",
    "wan-3.0": "Wan 3.0",
    "happywan": "HappyWan",
}

#: Spend envelopes (warn only, never a block): first episode of a new series, then continuing by band.
#: Sized when takes filmed on R2V ($1.20 a 15 s take); Turbo takes ($0.30, $0.60 from 2026-10-01) sit well
#: inside them, so they warn only on real overspend (redraws, re-takes). Kept, not tightened.
ENVELOPE_FIRST_USD: Final = 5.50
ENVELOPE_CONTINUING_USD: Final[dict[str, float]] = {
    "15s": 2.50,
    "30s": 5.00,
    "60s": 8.00,
}


def video_usd_per_second(
    endpoint_id: str, resolution: str, *, on: date
) -> Decimal | None:
    """Return a lane's verified per-second rate on a day.

    Parameters
    ----------
    endpoint_id
        Fal endpoint the take films on.
    resolution
        Provider resolution token (``768P``).
    on
        The day the take is filmed.

    Returns
    -------
    Decimal | None
        Dollars per second, or ``None`` when the lane has no verified price.
    """

    if endpoint_id == H3_MAX_R2V_ENDPOINT:
        return H3_MAX_R2V_USD_PER_SECOND.get(resolution.upper())
    if endpoint_id == WAN_3_0_FAL_ENDPOINT:
        return WAN_3_0_FAL_USD_PER_SECOND.get(resolution.upper())
    if endpoint_id in HAPPYWAN_FAL_ENDPOINTS:
        return HAPPYWAN_FAL_USD_PER_SECOND.get(resolution.upper())
    if endpoint_id == H3_MAX_TURBO_I2V_ENDPOINT and resolution.upper() == H3_RESOLUTION:
        return (
            H3_TURBO_PROMO_USD_PER_SECOND
            if on <= H3_TURBO_PROMO_LAST_DAY
            else H3_TURBO_USD_PER_SECOND
        )
    return None


def billed_seconds(endpoint_id: str, seconds: float) -> float:
    """Return the seconds one take films and is billed for on a lane.

    Parameters
    ----------
    endpoint_id
        Fal endpoint.
    seconds
        Requested take length.

    Returns
    -------
    float
        ``seconds``, raised to five on Turbo (the server compiles a shorter Turbo take at five).
    """

    if endpoint_id == H3_MAX_TURBO_I2V_ENDPOINT:
        return max(float(seconds), float(H3_TURBO_MIN_SECONDS))
    return float(seconds)


def reference_images_usd(endpoint_id: str, count: int) -> Decimal:
    """Return one take's reference-image surcharge (R2V charges past four; other lanes nothing).

    Parameters
    ----------
    endpoint_id
        Fal endpoint.
    count
        Reference images the take sends.

    Returns
    -------
    Decimal
        Dollars.
    """

    if endpoint_id != H3_MAX_R2V_ENDPOINT:
        return Decimal(0)
    return H3_MAX_R2V_EXTRA_REFERENCE_IMAGE_USD * max(
        0, count - H3_MAX_R2V_INCLUDED_REFERENCE_IMAGES
    )


def reference_images_ceiling(cast_count: int, endpoint_id: str) -> int:
    """Return the most images one take of a story sends to the video model.

    Parameters
    ----------
    cast_count
        Cast cards on the story: a ceiling, since one take sends a plate only for the named
        people in it (at most 8 of a series' up to 50).
    endpoint_id
        Fal endpoint. R2V sends the board and the take's people's plates; Turbo sends the board alone.

    Returns
    -------
    int
        ``1 + cast_count`` capped at nine on R2V; ``1`` on any other lane.
    """

    if endpoint_id != H3_MAX_R2V_ENDPOINT:
        return 1
    return min(H3_MAX_REFERENCE_IMAGES, 1 + max(0, cast_count))


def take_usd(
    endpoint_id: str,
    resolution: str,
    seconds: float,
    *,
    on: date,
    reference_images: int = 0,
) -> float | None:
    """Return one take's price: billed seconds times the rate, plus its reference images.

    Parameters
    ----------
    endpoint_id
        Fal endpoint.
    resolution
        Provider resolution token.
    seconds
        Seconds the take filmed (take facts) or will film.
    on
        The day the take is filmed.
    reference_images
        Reference images the take sends.

    Returns
    -------
    float | None
        Dollars rounded to cents; ``None`` for an unpriced lane.
    """

    rate = video_usd_per_second(endpoint_id, resolution, on=on)
    if rate is None:
        return None
    billed = Decimal(str(billed_seconds(endpoint_id, seconds)))
    total = rate * billed + reference_images_usd(endpoint_id, reference_images)
    return round(float(total), 2)


def server_lane(answer: dict | None) -> tuple[str, str] | None:
    """Read the endpoint and resolution a server answer says the story films on.

    Parameters
    ----------
    answer
        A batch estimate (``cost_estimate.video_endpoint_id`` / ``video_resolution``)
        or a take's ``take_facts`` (``endpoint_id`` / ``resolution``).

    Returns
    -------
    tuple[str, str] | None
        ``(endpoint, resolution)``, or ``None`` when the answer names no endpoint.
    """

    if not isinstance(answer, dict):
        return None
    cost = answer.get("cost_estimate")
    if isinstance(cost, dict) and cost.get("video_endpoint_id"):
        return str(cost["video_endpoint_id"]), str(
            cost.get("video_resolution") or H3_RESOLUTION
        )
    if answer.get("endpoint_id"):
        return str(answer["endpoint_id"]), str(
            answer.get("resolution") or H3_RESOLUTION
        )
    return None


def _server_text(answer: dict | None, key: str) -> str | None:
    """Read one optional text field from a server answer: ``cost_estimate`` first, then the top level."""

    if not isinstance(answer, dict):
        return None
    cost = answer.get("cost_estimate")
    for holder in (cost if isinstance(cost, dict) else {}, answer):
        value = holder.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def server_lane_label(answer: dict | None) -> str | None:
    """Read the server's own name for the video model a story films on (``lane_label``).

    Newer servers send it on the batch estimate (and may on take facts), so a
    lane the kit's table does not know still prints a real name. ``None`` on
    an older server: the kit then names the lane from its own table.
    """

    return _server_text(answer, "lane_label")


def server_take_line(answer: dict | None) -> str | None:
    """Read the server's one-line take price (``take_line``, e.g. "15 s at $0.04/s"), or ``None``."""

    return _server_text(answer, "take_line")


def known_lane(
    video_lane: str | None, *, server: tuple[str, str] | None = None
) -> bool:
    """Whether the kit's own price table can price this lane (today: the H3 endpoints only).

    A lane the table does not know (a new model the server added) is never
    priced or named by the kit: it shows the server's numbers or says they are
    unavailable, with no local-table alarm.
    """

    endpoint = lane_endpoint(video_lane, server=server)
    return endpoint is not None and endpoint[0] in LANE_LABELS


def lane_endpoint(
    video_lane: str | None, *, server: tuple[str, str] | None = None
) -> tuple[str, str] | None:
    """Return what a take on a lane pin films on: the server's word first, else the pin's default.

    Parameters
    ----------
    video_lane
        ``model_overrides.video``.
    server
        ``(endpoint, resolution)`` the server last named for this story (see :func:`server_lane`).

    Returns
    -------
    tuple[str, str] | None
        ``(endpoint, resolution)``; ``None`` when neither is known.
    """

    if server is not None:
        return server
    return LANE_DEFAULT_ENDPOINTS.get(video_lane or "")


def lane_take_usd(
    video_lane: str | None,
    seconds: float,
    *,
    on: date,
    reference_images: int = 0,
    server: tuple[str, str] | None = None,
) -> float | None:
    """Price one take on a lane pin, on the endpoint the server films it on.

    ``minimax-h3`` with no server answer is priced as Turbo: 15 s is $0.30
    through 2026-09-30 and $0.60 from 2026-10-01.

    Parameters
    ----------
    video_lane
        ``model_overrides.video``.
    seconds
        Take length.
    on
        Filming day.
    reference_images
        Reference images the take sends (charged on R2V only).
    server
        ``(endpoint, resolution)`` the server named for this story, when known.

    Returns
    -------
    float | None
        Dollars, or ``None`` when the endpoint has no verified price.
    """

    endpoint = lane_endpoint(video_lane, server=server)
    if endpoint is None:
        return None
    return take_usd(
        endpoint[0], endpoint[1], seconds, on=on, reference_images=reference_images
    )


def lane_label(video_lane: str | None, *, server: tuple[str, str] | None = None) -> str:
    """Return the operator's name for what a lane pin films on (``H3 Max Turbo``).

    Parameters
    ----------
    video_lane
        ``model_overrides.video``.
    server
        ``(endpoint, resolution)`` the server named for this story, when known.

    Returns
    -------
    str
        A short name; the endpoint or the pin itself when unknown.
    """

    endpoint = lane_endpoint(video_lane, server=server)
    return (
        LANE_LABELS.get(endpoint[0], endpoint[0])
        if endpoint
        else LANE_NAMES.get(
            video_lane or "", video_lane or "the server's default model"
        )
    )


def take_facts_usd(facts: dict, *, on: date) -> tuple[float, str] | None:
    """Price one filmed take from its take facts (the lane, length and references it really used).

    Parameters
    ----------
    facts
        ``take_facts`` from ``GET /v1/jobs/{take_job}/take-facts``.
    on
        Filming day.

    Returns
    -------
    tuple[float, str] | None
        Dollars and a one-line account (the server's ``usd`` when it sent one); ``None`` when the
        facts name no priced lane or length.
    """

    server_usd = facts.get("usd")
    if isinstance(server_usd, (int, float)) and not isinstance(server_usd, bool):
        return float(server_usd), "as the server priced it"
    endpoint = str(facts.get("endpoint_id") or "")
    resolution = str(facts.get("resolution") or "")
    seconds = facts.get("duration_seconds")
    if not endpoint or not resolution or not isinstance(seconds, (int, float)):
        return None
    clips = facts.get("shot_clips")
    if isinstance(clips, list) and clips:
        # A take filmed one clip per board row (the shot-clips test, 16-17 Oct 2026; removed 19 Oct):
        # each clip was billed on its own, so a re-collected Low Tide take keeps the price it was booked at.
        return _shot_clips_usd(clips)
    count = int(facts.get("reference_image_count") or 0)
    price = take_usd(
        endpoint, resolution, float(seconds), on=on, reference_images=count
    )
    if price is None:
        return None
    label = LANE_LABELS.get(endpoint, endpoint)
    return (
        price,
        f"{label} {resolution}, {float(seconds):g} s, {count} reference image(s)",
    )


def _shot_clips_usd(clips: list) -> tuple[float, str] | None:
    """Book a shot-clips take at the dollars the server priced each clip (``billed_usd``); never re-priced here."""

    total = 0.0
    lengths: list[str] = []
    for clip in clips:
        usd = clip.get("billed_usd") if isinstance(clip, dict) else None
        seconds = clip.get("billed_seconds") if isinstance(clip, dict) else None
        # A per-clip re-film: the server lists reused clips at $0 and adds the one new opening still.
        still = clip.get("opening_still_usd") if isinstance(clip, dict) else None
        try:
            total += float(usd) + (float(still) if still is not None else 0.0)
        except (TypeError, ValueError):
            return None
        lengths.append(
            f"{float(seconds):g}" if isinstance(seconds, (int, float)) else "?"
        )
    return (
        total,
        f"{len(lengths)} shot clip(s) of {' + '.join(lengths)} s, as the server priced them",
    )


def envelope_usd(*, first_episode: bool, band: str) -> float:
    """Return the warn-only spend envelope for an episode.

    Parameters
    ----------
    first_episode
        True for the first episode of a new series (plates, look and board included).
    band
        ``15s``, ``30s`` or ``60s``.

    Returns
    -------
    float
        Dollars.
    """

    return ENVELOPE_FIRST_USD if first_episode else ENVELOPE_CONTINUING_USD[band]


__all__ = [
    "ENVELOPE_CONTINUING_USD",
    "ENVELOPE_FIRST_USD",
    "FAL_BILLING_TIMEZONE",
    "H3_MAX_R2V_ENDPOINT",
    "H3_MAX_TURBO_I2V_ENDPOINT",
    "H3_TURBO_MIN_SECONDS",
    "LANE_DEFAULT_ENDPOINTS",
    "STILL_USD",
    "billed_seconds",
    "envelope_usd",
    "fal_billing_day",
    "known_lane",
    "lane_endpoint",
    "lane_label",
    "lane_take_usd",
    "reference_images_ceiling",
    "reference_images_usd",
    "server_lane",
    "server_lane_label",
    "server_take_line",
    "take_facts_usd",
    "take_usd",
    "video_usd_per_second",
]


#: Eleven v3 text-to-speech per 1,000 characters: the rate the server books an
#: audition at (fictora-drama ``prices.eleven_v3_tts_usd``, one charge per candidate).
ELEVEN_V3_USD_PER_1000_CHARS: Final = Decimal("0.10")
#: Voices one audition set renders when ``voice --count`` is not given.
AUDITION_DEFAULT_COUNT: Final = 8
#: Lines one audition reads (``creation.post.voice.AUDITION_MAX_LINES``).
AUDITION_LINES: Final = 3
#: The server's longest new audition wording, in characters (``MAX_AUDITION_TEXT_CHARS``).
AUDITION_MAX_TEXT_CHARS: Final = 300


def audition_usd(
    lines: list[str] | tuple[str, ...], count: int = AUDITION_DEFAULT_COUNT
) -> Decimal:
    """What one audition set costs: every candidate reads the same lines, priced per character.

    The kit used to quote a flat $0.30 a character (a runbook figure) while the
    server booked about $0.015-0.035 (Gallery L-20261008-25, Dead Heat). This is
    the server's own formula, so the quote and the ledger agree. With no lines
    known it prices the longest audition the server accepts, so it never under-quotes.
    """

    spoken = [str(line).strip() for line in lines if str(line).strip()][:AUDITION_LINES]
    chars = len(" ".join(spoken)) if spoken else AUDITION_MAX_TEXT_CHARS
    per_voice = Decimal(chars) * ELEVEN_V3_USD_PER_1000_CHARS / 1000
    return (per_voice * max(1, int(count))).quantize(Decimal("0.001"))


def audition_quote(
    lines: list[str] | tuple[str, ...], count: int = AUDITION_DEFAULT_COUNT
) -> str:
    """The audition price as the desk says it: ``about $0.05`` (never below a cent)."""

    usd = max(audition_usd(lines, count), Decimal("0.01"))
    return f"about ${usd:.2f}"
