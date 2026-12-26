"""Story objects from the desk: ``props``, ``redraw-prop`` and ``remove-prop`` (L-20261014-1).

The skill told operators to POST ``/props/{id}/redraw`` by hand "then `step`
draws it". ``step`` only draws at ``ready_cast_enrol`` and sent the plates
job's fixed key, so a hand-rewound desk got the finished job back: "Cast
drawn", nothing drawn. ``redraw-prop`` records the note and draws in one go
under a key of its own; ``step`` now changes its key when what is owed changed.
"""

from __future__ import annotations

import copy
import hashlib
import io
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import SHOWN_PRICES, set_phase
from creation import episode_commands as ec
from creation import orchestrate
from creation import prop_commands as pc
from creation.cli_produce import main as produce_main
from creation.episode_commands import CommandStopped
from creation.harness.http_util import ConnectionDropped
from creation.ops.state import load_series
from creation.production_state import load_production
from fake_api import FakeApi, api_refused, png_bytes

SIGN_ID = "prop_wooden_sign"
REDRAW = f"/v1/spines/sp1/props/{SIGN_ID}/redraw"
ENROL = "/v1/spines/sp1/cast/enrol"
DELETE = f"/v1/spines/sp1/props/{SIGN_ID}"
NOTE = "carved wood, the letters cut in, never painted"
PRICE_ONE = "Objects for episode 1: 1 picture(s): Wooden Sign redrawn, about $0.30. Nothing drawn yet."
ADVICE = (
    "Redrawing adds $0.30 per object to this episode. Objects usually read fine on the board, "
    "so only redraw if the object is wrong for the story."
)
#: ``step``'s plates/boards price shape: the price line, then the confirm hint.
PRICE_LINE = re.compile(
    r"^\w+ for episode \d+: .+, about \$\d+\.\d\d\. Nothing drawn yet\.$"
)
CONFIRM_LINE = re.compile(r"^Human yes, then `fictora-produce .+ --confirm-spend`\.$")


def _ask_lines(text: str) -> list[str]:
    lines = text.rstrip().splitlines()
    start = next(i for i, line in enumerate(lines) if PRICE_LINE.match(line))
    return lines[start : start + 3]


def _redraw(desk: Path, out: io.StringIO | None = None, **kw: Any) -> Path | None:
    """Ask, then redraw with the human's yes (the two runs an operator makes)."""

    out = out or io.StringIO()
    kw.setdefault("prop", "Wooden Sign")
    kw.setdefault("note", NOTE)
    assert pc.run_redraw_prop(desk, out=out, **kw) is None, "the first run only asks"
    return pc.run_redraw_prop(desk, out=out, confirm_spend=True, **kw)


def _sign(**over: Any) -> dict[str, Any]:
    return {
        "prop_id": SIGN_ID,
        "name": "Wooden Sign",
        "object_kind": "sign",
        "scale_clause": "a shop sign",
        "creator_notes": [],
        **over,
    }


def _picture(**over: Any) -> dict[str, Any]:
    return {
        "relation_type": "prop",
        "relation_id": SIGN_ID,
        "kind": "still",
        "url": "https://r2.example/sign-v1.png",
        "stale": False,
        "review_state": "approved",
        **over,
    }


def _digest(note: str = NOTE) -> str:
    return hashlib.sha256(" ".join(note.split()).casefold().encode()).hexdigest()[:10]


def _serve(api: FakeApi, *, draws: bool = True) -> dict[str, int]:
    """A server: the redraw route notes and marks stale; enrol draws only what is owed."""

    api.spine_doc["props"] = [_sign()]
    api.spine_doc["media_assets"].append(_picture())
    count = {"enrol": 0}

    def redraw(_m: str, _p: str, body: dict[str, Any] | None) -> dict[str, Any]:
        card = api.spine_doc["props"][0]
        card["creator_notes"].append(
            {"note_id": f"pn{len(card['creator_notes'])}", "text": (body or {})["text"]}
        )
        for asset in api.spine_doc["media_assets"]:
            if asset.get("relation_type") == "prop":
                asset["stale"] = True
        return api.spine_doc

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        count["enrol"] += 1
        job = f"job_enrol_{count['enrol']}"
        api.jobs[job] = {"job_id": job, "status": "completed"}
        if draws:
            for asset in api.spine_doc["media_assets"]:
                if asset.get("relation_type") in ("prop", "cast_card") and asset.get(
                    "stale"
                ):
                    asset["stale"] = False
                    asset["review_state"] = "pending"
                    asset["url"] = f"{asset['url']}?v{count['enrol']}"
        return {"job_id": job}

    api.routes[("POST", REDRAW)] = redraw
    api.routes[("POST", ENROL)] = enrol
    return count


def _enrol_keys(api: FakeApi) -> list[str | None]:
    return [k for m, p, _b, k in api.calls if m == "POST" and p == ENROL]


# --- props ----------------------------------------------------------------------------------


def test_props_lists_each_object_with_its_picture_state_and_file(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    plates = desk / "ep01" / "plates"
    plates.mkdir(parents=True, exist_ok=True)
    (plates / "object-wooden-sign-ep01-v1.png").write_bytes(png_bytes())
    api.spine_doc["props"].append(_sign(prop_id="prop_ring", name="Ring"))
    out = io.StringIO()

    rows = pc.run_props(desk, out=out)

    assert [(r["name"], r["prop_id"], r["picture"]) for r in rows] == [
        ("Wooden Sign", SIGN_ID, "approved"),
        ("Ring", "prop_ring", "none"),
    ]
    assert rows[0]["file"].endswith("object-wooden-sign-ep01-v1.png")
    assert "nothing sent" in out.getvalue()
    assert [m for m, *_ in api.calls] == ["GET"], "read-only"


@pytest.mark.parametrize(
    ("asset", "state"),
    [
        (None, "none"),
        (_picture(review_state="pending"), "drawn"),
        (_picture(stale=True), "stale-redraw-asked"),
        (_picture(), "approved"),
    ],
)
def test_picture_states(asset: dict[str, Any] | None, state: str) -> None:
    from creation.story_objects import picture_state

    spine = {"props": [_sign()], "media_assets": [asset] if asset else []}
    assert picture_state(spine, SIGN_ID) == state


# --- redraw-prop ----------------------------------------------------------------------------


@pytest.mark.parametrize("confirm", [False, True])
def test_redraw_prop_stops_plainly_while_suggested_objects_wait(
    desk: Path, api: FakeApi, confirm: bool
) -> None:
    set_phase(desk, "wait_board")
    _serve(api)
    api.spine_doc["props"].append(
        _sign(prop_id="prop_lamp", name="Paper lamp", proposed=True)
    )
    out = io.StringIO()

    with pytest.raises(
        CommandStopped,
        match=r"1 suggested object\(s\) are waiting: Paper lamp\. The picture job would draw them too, "
        r"so keep each with `keep-prop` or remove it with `remove-prop` first, then run redraw-prop again",
    ):
        pc.run_redraw_prop(
            desk, prop="wooden sign", note=NOTE, confirm_spend=confirm, out=out
        )

    assert "about $" not in out.getvalue()
    assert api.posted(ENROL) == []
    assert api.posted(REDRAW) == []
    assert load_production(desk).drawing_estimates == {}
    assert load_series(desk).spend_log == []


def test_redraw_prop_notes_draws_under_its_own_key_and_books_one_picture(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "wait_board")
    count = _serve(api)
    plates = desk / "ep01" / "plates"
    plates.mkdir(parents=True, exist_ok=True)
    old = plates / "object-wooden-sign-ep01-v1.png"
    old.write_bytes(png_bytes(200))
    out = io.StringIO()

    path = _redraw(desk, out, prop="wooden sign")

    text = out.getvalue()
    assert PRICE_ONE in text and ADVICE in text
    assert api.posted(REDRAW) == [{"spine_version": "v5", "text": NOTE}]
    prefix = load_production(desk).idempotency_prefix
    assert _enrol_keys(api) == [f"{prefix}-prop-{SIGN_ID}-{_digest()}-a1"]
    assert count["enrol"] == 1
    assert path is not None and path.name == "object-wooden-sign-ep01-v2.png"
    assert old.read_bytes() == png_bytes(200), "the older picture is never overwritten"
    assert [(e.unit, e.usd) for e in load_series(desk).spend_log] == [
        (f"object-redraw:{SIGN_ID}", 0.30)
    ]
    assert load_production(desk).phase == "wait_board", "the step is never moved"
    assert "approve --desk" in text and "--gate plates --again" in text


def test_redraw_prop_at_the_plates_gate_asks_for_the_one_yes(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "wait_plates")
    _serve(api)
    out = io.StringIO()

    _redraw(desk, out, prop=SIGN_ID)

    assert "one yes covers the cast and objects" in out.getvalue()
    assert load_production(desk).phase == "wait_plates"


def test_an_unknown_object_lists_the_objects_and_sends_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(api)

    code = produce_main(
        ["redraw-prop", "--desk", str(desk), "--prop", "umbrella", "--note", NOTE]
    )

    assert code == 2
    assert "Wooden Sign (prop_wooden_sign)" in capsys.readouterr().err
    assert [m for m, *_ in api.calls] == ["GET"]
    assert load_series(desk).spend_log == []


def test_a_note_already_recorded_and_still_owed_is_not_sent_again(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    api.spine_doc["props"][0]["creator_notes"] = [{"note_id": "pn0", "text": NOTE}]
    api.spine_doc["media_assets"][-1]["stale"] = True

    path = _redraw(desk)

    assert path is not None
    assert api.posted(REDRAW) == []
    assert len(api.posted(ENROL)) == 1


def test_a_note_already_drawn_sends_nothing(desk: Path, api: FakeApi) -> None:
    _serve(api)
    api.spine_doc["props"][0]["creator_notes"] = [{"note_id": "pn0", "text": NOTE}]
    out = io.StringIO()

    assert pc.run_redraw_prop(desk, prop="Wooden Sign", note=NOTE, out=out) is None

    assert "Nothing was sent or paid" in out.getvalue()
    assert [m for m, *_ in api.calls] == ["GET"]


def test_more_than_one_picture_owed_is_priced_and_waits_for_the_yes(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_ren":
            asset["stale"] = True
    out = io.StringIO()

    assert pc.run_redraw_prop(desk, prop="Wooden Sign", note=NOTE, out=out) is None

    text = out.getvalue()
    price, advice, confirm = _ask_lines(text)
    assert price == (
        "Objects for episode 1: 2 picture(s): Wooden Sign redrawn, plus Ren "
        "(already owed a picture), about $0.60. Nothing drawn yet."
    )
    assert advice == ADVICE and CONFIRM_LINE.match(confirm)
    assert "--confirm-spend" in text
    assert api.posted(REDRAW) == [] and api.posted(ENROL) == []

    path = pc.run_redraw_prop(
        desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
    )

    assert path is not None
    assert sorted(e.unit for e in load_series(desk).spend_log) == [
        f"object-redraw:{SIGN_ID}",
        "plate-owed:cast_ren",
    ]
    assert (desk / "ep01" / "plates" / "plate-ep01-2-v1.png").is_file()


def _note_only(desk: Path, out: io.StringIO | None = None, **kw: Any) -> Path | None:
    kw.setdefault("prop", "Wooden Sign")
    kw.setdefault("note", NOTE)
    return pc.run_redraw_prop(desk, note_only=True, out=out or io.StringIO(), **kw)


def test_note_only_posts_the_note_once_and_draws_and_prices_nothing(
    desk: Path, api: FakeApi
) -> None:
    count = _serve(api)
    before = load_production(desk)
    out = io.StringIO()

    assert _note_only(desk, out) is None

    assert out.getvalue().strip() == (
        "Noted the redraw for Wooden Sign; nothing was drawn. Mark any others, then run "
        f"`draw-props --desk {desk}` to see the price for drawing them together."
    )
    assert api.posted(REDRAW) == [{"spine_version": "v5", "text": NOTE}]
    assert api.posted(ENROL) == [] and count["enrol"] == 0
    after = load_production(desk)
    assert (after.pending, after.attempts, after.drawing_estimates) == (
        before.pending,
        before.attempts,
        before.drawing_estimates,
    )
    assert load_series(desk).spend_log == []
    assert pc.picture_state(api.spine_doc, SIGN_ID) == "stale-redraw-asked"

    again = io.StringIO()
    assert _note_only(desk, again) is None
    assert len(api.posted(REDRAW)) == 1, "the same note is not sent twice"
    assert "already carries this note" in again.getvalue()


def test_note_only_still_marks_while_suggested_objects_wait(
    desk: Path, api: FakeApi
) -> None:
    count = _serve(api)
    api.spine_doc["props"].append(
        _sign(prop_id="prop_lamp", name="Paper lamp", proposed=True)
    )

    assert _note_only(desk) is None

    assert api.posted(REDRAW) == [{"spine_version": "v5", "text": NOTE}]
    assert api.posted(ENROL) == [] and count["enrol"] == 0


def test_note_only_on_an_object_with_a_note_already_and_no_picture_posts_nothing(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    api.spine_doc["media_assets"] = []
    api.spine_doc["props"][0]["creator_notes"] = [{"note_id": "pn0", "text": NOTE}]

    with pytest.raises(CommandStopped, match="has no picture yet"):
        _note_only(desk)

    assert api.posted(REDRAW) == []


@pytest.mark.parametrize(
    ("over", "assets", "words"),
    [
        (
            {"proposed": True},
            True,
            "is only a suggestion; keep it first with `keep-prop`.",
        ),
        ({}, False, "has no picture yet; `draw-props` draws it without a note."),
    ],
)
def test_note_only_refuses_a_suggestion_or_an_object_with_no_picture(
    desk: Path,
    api: FakeApi,
    capsys: pytest.CaptureFixture[str],
    over: dict[str, Any],
    assets: bool,
    words: str,
) -> None:
    _serve(api)
    api.spine_doc["props"][0].update(over)
    if not assets:
        api.spine_doc["media_assets"] = []

    code = produce_main(
        ["redraw-prop", "--desk", str(desk), "--prop", "Wooden Sign", "--note", NOTE]
        + ["--note-only"]
    )

    assert code == 2
    assert f"Wooden Sign {words}" in capsys.readouterr().err
    assert api.posted(REDRAW) == [] and api.posted(ENROL) == []


@pytest.mark.parametrize("flag", ["--confirm-spend", "--fresh"])
def test_note_only_is_refused_with_confirm_spend_or_fresh(
    desk: Path, api: FakeApi, flag: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(api)

    code = produce_main(
        ["redraw-prop", "--desk", str(desk), "--prop", "Wooden Sign", "--note", NOTE]
        + ["--note-only", flag]
    )

    assert code == 2
    assert "cannot be combined" in capsys.readouterr().err
    assert api.calls == []


def test_draw_props_prices_objects_marked_with_note_only(
    desk: Path, api: FakeApi
) -> None:
    from creation import missing_props as mp

    ids = {"prop_a": "Lamp", "prop_b": "Key", "prop_c": "Cup"}
    api.spine_doc["props"] = [
        {"prop_id": pid, "name": name, "object_kind": "thing", "creator_notes": []}
        for pid, name in ids.items()
    ]
    api.spine_doc["media_assets"] += [
        _picture(relation_id=pid, url=f"https://r2.example/{pid}.png") for pid in ids
    ]

    def redraw(_m: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        pid = path.split("/props/")[1].split("/")[0]
        next(c for c in api.spine_doc["props"] if c["prop_id"] == pid)[
            "creator_notes"
        ].append({"note_id": "n", "text": (body or {})["text"]})
        for asset in api.spine_doc["media_assets"]:
            if asset.get("relation_id") == pid:
                asset["stale"] = True
        return api.spine_doc

    for pid in ids:
        api.routes[("POST", f"/v1/spines/sp1/props/{pid}/redraw")] = redraw
    api.routes[("GET", "/v1/spines/sp1/story-objects/missing")] = {
        "objects": [],
        "pictures_owed": 3,
        "draw_cost_usd": 0.9,
    }
    for name in ids.values():
        _note_only(desk, prop=name)

    out = io.StringIO()
    assert mp.run_draw_props(desk, out=out) == []

    said = out.getvalue()
    assert "3 object picture(s) owed; drawing them costs about $0.90 in all." in said
    assert "Objects: Lamp, Key, Cup" in said
    assert "Nothing was drawn. Run again with --confirm-spend to draw." in said
    assert api.posted(ENROL) == []

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        api.jobs["job_e"] = {"job_id": "job_e", "status": "completed"}
        for asset in api.spine_doc["media_assets"]:
            asset["stale"] = False
            asset["source_job_id"] = f"drawn_{asset['relation_id']}"
            asset["url"] += "?v2"
        return {"job_id": "job_e"}

    api.routes[("POST", ENROL)] = enrol
    mp.run_draw_props(desk, confirm_spend=True, out=io.StringIO())
    assert len(api.posted(ENROL)) == 1, "the count guard let the yes through"


def test_confirm_spend_without_a_shown_price_sends_nothing(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_ren":
            asset["stale"] = True
    out = io.StringIO()

    # A yes the kit cannot honour stops (exit 2), so `a && b` never runs b over a silent no-op
    # (L-20261014-28).
    with pytest.raises(
        CommandStopped, match="did NOT draw Wooden Sign: no price was shown"
    ):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=out
        )

    assert "No price shown for this redraw yet." in out.getvalue()
    assert api.posted(ENROL) == []


def test_confirm_spend_after_the_price_changed_stops_and_sends_nothing(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_ren":
            asset["stale"] = True
    pc.run_redraw_prop(desk, prop="Wooden Sign", note=NOTE, out=io.StringIO())
    # Another command on the desk settles what was owed: the total shown is no longer the price.
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_ren":
            asset["stale"] = False

    with pytest.raises(CommandStopped, match=r"price changed from \$0\.60 to \$0\.30"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )

    assert api.posted(ENROL) == [] and api.posted(REDRAW) == []


def test_fresh_is_its_own_job(desk: Path, api: FakeApi) -> None:
    _serve(api)

    _redraw(desk, fresh=True)

    assert api.posted(REDRAW) == [{"spine_version": "v5", "text": NOTE}], (
        "--fresh changes only the key: the server has no fresh field"
    )
    assert str(_enrol_keys(api)[0]).endswith(f"-prop-{SIGN_ID}-{_digest()}-fresh-a1")


def test_fresh_draws_again_with_a_note_already_drawn(desk: Path, api: FakeApi) -> None:
    _serve(api)
    api.spine_doc["props"][0]["creator_notes"] = [{"note_id": "pn0", "text": NOTE}]

    path = _redraw(desk, fresh=True)

    assert path is not None
    assert len(api.posted(REDRAW)) == 1, "sent again only to mark the picture owed"
    assert str(_enrol_keys(api)[0]).endswith("-fresh-a1")


def test_a_job_handed_back_without_a_new_picture_stops_and_books_nothing(
    desk: Path, api: FakeApi
) -> None:
    _serve(api, draws=False)

    with pytest.raises(ec.CommandStopped, match="no new picture"):
        _redraw(desk)

    assert load_series(desk).spend_log == []


def test_a_story_changed_mid_redraw_sends_nothing_more_and_asks_a_fresh_price(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)

    def stale(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        api.jobs["job_stale"] = {
            "job_id": "job_stale",
            "status": "failed",
            "error": {
                "code": "plan_media_spine_version_stale",
                "message": "the spine changed",
            },
        }
        return {"job_id": "job_stale"}

    api.routes[("POST", ENROL)] = stale

    with pytest.raises(
        CommandStopped, match="The story changed after the price was shown"
    ):
        _redraw(desk)

    assert len(api.posted(ENROL)) == 1, "no second send under the old price"
    with pytest.raises(CommandStopped, match="no price was shown"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )
    assert len(api.posted(ENROL)) == 1
    assert load_series(desk).spend_log == []


def test_a_failed_redraw_job_forgets_the_price_so_the_old_yes_never_resends(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)

    def failed(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        api.jobs["job_failed"] = {
            "job_id": "job_failed",
            "status": "failed",
            "error": {
                "code": "provider_failed",
                "message": "the picture service failed",
            },
        }
        return {"job_id": "job_failed"}

    api.routes[("POST", ENROL)] = failed

    with pytest.raises(CommandStopped, match="provider_failed|picture service failed"):
        _redraw(desk)

    with pytest.raises(CommandStopped, match="no price was shown"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )
    assert len(api.posted(ENROL)) == 1
    assert load_series(desk).spend_log == []


def test_a_refused_redraw_job_forgets_the_price_and_the_key(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    api.routes[("POST", ENROL)] = api_refused(409, "pitch_not_approved", ENROL)

    with pytest.raises(
        CommandStopped,
        match=r"^The server refused the picture job: HTTP 409 .*pitch_not_approved: .*"
        r"Nothing was sent; run the command again for a fresh price\.$",
    ):
        _redraw(desk)

    unit = f"prop-{SIGN_ID}-{_digest()}"
    production = load_production(desk)
    assert unit not in production.pending
    assert unit not in production.drawing_estimates
    assert production.attempts[unit] == 1
    with pytest.raises(CommandStopped, match="no price was shown"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )
    assert len(api.posted(ENROL)) == 1
    assert load_series(desk).spend_log == []


def test_a_redraw_job_already_sent_resumes_and_books_though_a_suggestion_appeared(
    desk: Path, api: FakeApi
) -> None:
    count = _serve(api)
    draw = api.routes[("POST", ENROL)]

    def lost_once(m: str, p: str, body: dict[str, Any] | None) -> dict[str, Any]:
        api.routes[("POST", ENROL)] = draw
        raise httpx.ReadTimeout("timed out")

    api.routes[("POST", ENROL)] = lost_once
    with pytest.raises(httpx.ReadTimeout):
        _redraw(desk)
    api.spine_doc["props"].append(
        _sign(prop_id="prop_lamp", name="Paper lamp", proposed=True)
    )

    path = pc.run_redraw_prop(
        desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
    )

    assert path is not None
    assert count["enrol"] == 1
    assert [e.unit for e in load_series(desk).spend_log] == [f"object-redraw:{SIGN_ID}"]


@pytest.mark.parametrize(
    "lost",
    [
        httpx.ConnectError("connection refused"),
        httpx.ReadTimeout("timed out"),
        api_refused(500, "internal_error", ENROL),
        api_refused(409, "idempotency_conflict", ENROL),
        api_refused(403, None, ENROL),
    ],
    ids=["connect", "timeout", "5xx", "idempotency_conflict", "no_drama_code"],
)
def test_a_redraw_send_with_no_clear_refusal_resumes_under_the_same_key(
    desk: Path, api: FakeApi, lost: BaseException
) -> None:
    count = _serve(api)
    draw = api.routes[("POST", ENROL)]

    def lost_once(m: str, p: str, body: dict[str, Any] | None) -> dict[str, Any]:
        api.routes[("POST", ENROL)] = draw
        raise lost

    api.routes[("POST", ENROL)] = lost_once
    with pytest.raises(type(lost)):
        _redraw(desk)

    path = pc.run_redraw_prop(
        desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
    )

    assert path is not None
    keys = _enrol_keys(api)
    assert len(keys) == 2 and keys[0] == keys[1], "resent under the same key"
    assert str(keys[0]).endswith(f"-prop-{SIGN_ID}-{_digest()}-a1")
    assert count["enrol"] == 1, "one job admitted in all"
    assert len(load_series(desk).spend_log) == 1


def test_a_refused_redraw_resend_after_a_lost_answer_keeps_the_key_and_the_price(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)

    def lost(*_a: Any) -> dict[str, Any]:
        raise httpx.ReadTimeout("timed out")

    api.routes[("POST", ENROL)] = lost
    with pytest.raises(httpx.ReadTimeout):
        _redraw(desk)
    api.routes[("POST", ENROL)] = api_refused(409, "pitch_not_approved", ENROL)

    with pytest.raises(CommandStopped, match="The server refused a resend"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )

    unit = f"prop-{SIGN_ID}-{_digest()}"
    production = load_production(desk)
    assert production.pending[unit]["key"].endswith(f"-{unit}-a1")
    assert unit in production.drawing_estimates
    assert unit not in production.attempts, "no new key"
    keys = _enrol_keys(api)
    assert len(keys) == 2 and keys[0] == keys[1]


@pytest.mark.parametrize("ended", ["failed", "cancelled"])
def test_a_saved_redraw_job_that_ended_is_never_restarted_under_the_old_yes(
    desk: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    _serve(api, draws=False)
    pc.run_redraw_prop(desk, prop="Wooden Sign", note=NOTE, out=io.StringIO())
    poll = api.poll_job

    def watch_cut_off(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise KeyboardInterrupt

    monkeypatch.setattr(api, "poll_job", watch_cut_off)
    with pytest.raises(KeyboardInterrupt):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )
    monkeypatch.setattr(api, "poll_job", poll)
    api.routes[("GET", "/v1/video-generations/job_enrol_1")] = {
        "job_id": "job_enrol_1",
        "status": ended,
    }

    with pytest.raises(CommandStopped, match=f"ended {ended}; nothing more was sent"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )

    assert len(api.posted(ENROL)) == 1, "never sent again under the old yes"
    with pytest.raises(CommandStopped, match="no price was shown"):
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=True, out=io.StringIO()
        )
    assert len(api.posted(ENROL)) == 1
    assert load_series(desk).spend_log == []


def test_one_picture_still_waits_for_the_yes_and_spends_nothing(
    desk: Path, api: FakeApi, capsys: pytest.CaptureFixture[str]
) -> None:
    """The human's yes comes before any spend, even for one picture (founder, 14 Oct 2026)."""

    _serve(api)
    argv = ["redraw-prop", "--desk", str(desk), "--prop", "Wooden Sign", "--note", NOTE]

    assert produce_main(argv) == 0

    text = capsys.readouterr().out
    price, advice, confirm = _ask_lines(text)
    assert (price, advice) == (PRICE_ONE, ADVICE)
    assert confirm.startswith("Human yes, then `fictora-produce redraw-prop --desk ")
    assert confirm.endswith(f'--prop "Wooden Sign" --note "{NOTE}" --confirm-spend`.')
    assert api.posted(REDRAW) == [] and api.posted(ENROL) == []
    assert load_series(desk).spend_log == []

    assert produce_main([*argv, "--confirm-spend"]) == 0

    assert len(api.posted(ENROL)) == 1
    assert [e.unit for e in load_series(desk).spend_log] == [f"object-redraw:{SIGN_ID}"]


def test_the_object_price_has_the_same_shape_as_steps_plates_and_boards_price(
    desk: Path, api: FakeApi
) -> None:
    from creation.orchestrate import drawing_spend_stop

    _serve(api)
    out = io.StringIO()
    pc.run_redraw_prop(desk, prop="Wooden Sign", note=NOTE, out=out)
    price, _advice, confirm = _ask_lines(out.getvalue())

    for kind in ("plates", "boards"):
        stop = drawing_spend_stop(
            desk, load_production(desk), kind=kind, count=1, confirm_spend=False
        )
        assert stop is not None
        step_price, step_confirm = stop.message.splitlines()
        assert PRICE_LINE.match(step_price) and CONFIRM_LINE.match(step_confirm)
    assert PRICE_LINE.match(price) and CONFIRM_LINE.match(confirm)


# --- remove-prop ----------------------------------------------------------------------------


def _no_boards(api: FakeApi) -> None:
    api.spine_doc["media_assets"] = [
        a for a in api.spine_doc["media_assets"] if a.get("relation_type") != "episode"
    ]


def test_remove_prop_deletes_with_a_key_and_moves_the_pictures_aside(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    _no_boards(api)

    def removed(_m: str, _p: str, body: dict[str, Any] | None) -> dict[str, Any]:
        assert body is None, "no body on the remove (fictora-drama #786)"
        api.spine_doc["props"] = []
        return copy.deepcopy(api.spine_doc)

    api.routes[("DELETE", DELETE)] = removed
    plates = desk / "ep01" / "plates"
    plates.mkdir(parents=True, exist_ok=True)
    (plates / "object-wooden-sign-ep01-v1.png").write_bytes(png_bytes())
    out = io.StringIO()

    moved = pc.run_remove_prop(desk, prop="wooden sign", out=out)

    prefix = load_production(desk).idempotency_prefix
    assert [(m, p, k) for m, p, _b, k in api.calls if m == "DELETE"] == [
        ("DELETE", DELETE, f"{prefix}-prop-remove-{SIGN_ID}")
    ]
    assert [m for m, *_ in api.calls].count("GET") == 1, "the 200 answer is the story"
    assert [p.name for p in moved] == ["object-wooden-sign-ep01-v1.png"]
    assert moved[0].parent == desk / "objects" / "removed"
    assert not (plates / "object-wooden-sign-ep01-v1.png").exists()
    assert "Free" in out.getvalue()
    assert load_series(desk).spend_log == []


def test_remove_prop_is_refused_on_the_desk_once_the_episode_has_a_board(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)  # the fixture's spine has episode 1's board drawn

    with pytest.raises(ec.CommandStopped, match="already has a drawn board"):
        pc.run_remove_prop(desk, prop="Wooden Sign", out=io.StringIO())
    assert [m for m, *_ in api.calls] == ["GET"]


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ((409, {"error": {"code": "prop_on_board"}}), "already on a drawn board"),
        ((404, {"error": {"code": "prop_not_found"}}), "no longer on the story"),
        (
            (400, {"error": {"code": "idempotency_key_required"}}),
            "wants an Idempotency-Key",
        ),
        ((404, {"detail": "Not Found"}), "needs the server update"),
        ((405, {"detail": "Method Not Allowed"}), "needs the server update"),
    ],
)
def test_remove_prop_says_the_servers_refusal_plainly(
    desk: Path, api: FakeApi, answer: tuple[int, Any], says: str
) -> None:
    _serve(api)
    _no_boards(api)
    api.routes[("DELETE", DELETE)] = answer
    plates = desk / "ep01" / "plates"
    plates.mkdir(parents=True, exist_ok=True)
    kept = plates / "object-wooden-sign-ep01-v1.png"
    kept.write_bytes(png_bytes())

    with pytest.raises(ec.CommandStopped, match=says):
        pc.run_remove_prop(desk, prop="Wooden Sign", out=io.StringIO())
    assert kept.is_file(), "nothing moved when the server did not remove it"


# --- step: the plates key never replays a finished job (the regression) ----------------------


def _plates_step(desk: Path, api: FakeApi) -> None:
    set_phase(desk, "ready_cast_enrol", drawing_estimates=dict(SHOWN_PRICES))


def test_a_first_plates_step_keeps_its_key(desk: Path, api: FakeApi) -> None:
    count = _serve(api)
    api.spine_doc["props"] = [_sign()]
    plates = [
        a
        for a in api.spine_doc["media_assets"]
        if a.get("relation_type") == "cast_card"
    ]
    api.spine_doc["media_assets"] = [
        a
        for a in api.spine_doc["media_assets"]
        if a.get("relation_type") not in ("cast_card", "prop")
    ]

    def enrol(_m: str, _p: str, _body: dict[str, Any] | None) -> dict[str, Any]:
        count["enrol"] += 1
        api.spine_doc["media_assets"].extend(copy.deepcopy(plates))
        api.spine_doc["media_assets"].append(_picture(review_state="pending"))
        api.jobs["job_first"] = {"status": "completed"}
        return {"job_id": "job_first"}

    api.routes[("POST", ENROL)] = enrol
    _plates_step(desk, api)

    result = orchestrate.run_step(desk, confirm_spend=True)

    prefix = load_production(desk).idempotency_prefix
    assert _enrol_keys(api) == [f"{prefix}-step-ep1-cast-enrol"]
    assert "Cast drawn" in result.message


def test_a_rewound_plates_step_never_replays_the_finished_job(
    desk: Path, api: FakeApi
) -> None:
    """L-20261014-1: plates drawn, an object redraw asked by hand, desk rewound to the plates step."""

    _serve(api)
    api.spine_doc["media_assets"][-1]["stale"] = True  # the hand-POSTed redraw
    _plates_step(desk, api)

    orchestrate.run_step(desk, confirm_spend=True)

    prefix = load_production(desk).idempotency_prefix
    (key,) = _enrol_keys(api)
    assert key != f"{prefix}-step-ep1-cast-enrol", "the old, finished job's key"
    assert str(key).startswith(f"{prefix}-step-ep1-cast-enrol-o")


def test_a_second_plates_job_of_the_episode_gets_a_new_key(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    api.spine_doc["media_assets"][-1]["stale"] = True
    _plates_step(desk, api)
    orchestrate.run_step(desk, confirm_spend=True)
    api.spine_doc["media_assets"][-1]["stale"] = True
    _plates_step(desk, api)

    orchestrate.run_step(desk, confirm_spend=True)

    first, second = _enrol_keys(api)
    assert first != second


def test_an_in_flight_plates_job_is_picked_up_under_the_same_key(
    desk: Path, api: FakeApi
) -> None:
    _serve(api)
    api.spine_doc["media_assets"][-1]["stale"] = True
    api.routes[("POST", ENROL)] = ConnectionDropped("connection dropped")
    _plates_step(desk, api)
    with pytest.raises(SystemExit):
        orchestrate.run_step(desk, confirm_spend=True)
    # Part of the job landed before the re-run: what is owed now differs.
    for asset in api.spine_doc["media_assets"]:
        if asset.get("relation_id") == "cast_ren":
            asset["stale"] = True
    api.routes[("POST", ENROL)] = {"job_id": "job_again"}
    api.jobs["job_again"] = {"status": "completed"}

    orchestrate.run_step(desk, confirm_spend=True)

    first, second = _enrol_keys(api)
    assert first == second


OTHER_SIGN_ID = "prop_wooden_sign_2"


def _two_signs(api: FakeApi) -> None:
    _serve(api)
    api.spine_doc["props"].append(_sign(prop_id=OTHER_SIGN_ID, name="wooden  SIGN"))


@pytest.mark.parametrize("confirm", [False, True], ids=["asking", "with the yes"])
def test_a_name_two_objects_share_stops_the_redraw_before_anything_is_sent_or_paid(
    desk: Path, api: FakeApi, confirm: bool
) -> None:
    set_phase(desk, "wait_board")
    _two_signs(api)
    out = io.StringIO()

    with pytest.raises(CommandStopped) as stopped:
        pc.run_redraw_prop(
            desk, prop="Wooden Sign", note=NOTE, confirm_spend=confirm, out=out
        )

    said = str(stopped.value)
    assert (
        said.startswith("2 objects are called 'Wooden Sign'")
        and "Nothing was sent or paid" in said
    )
    assert SIGN_ID in said and OTHER_SIGN_ID in said

    assert "about $" not in out.getvalue()
    assert api.posted(REDRAW) == [] and api.posted(ENROL) == []
    assert load_production(desk).drawing_estimates == {}
    assert load_series(desk).spend_log == []


def test_an_object_named_by_its_id_redraws_that_one_and_its_printed_command_names_the_id(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "wait_board")
    _two_signs(api)
    out = io.StringIO()

    _redraw(desk, out, prop=SIGN_ID)

    assert f'redraw-prop --desk {desk} --prop "{SIGN_ID}"' in out.getvalue()
    assert api.posted(REDRAW) == [{"spine_version": "v5", "text": NOTE}]
    assert [e.unit for e in load_series(desk).spend_log] == [f"object-redraw:{SIGN_ID}"]


@pytest.mark.parametrize("command", ["keep", "remove"])
def test_keeping_or_removing_by_a_shared_name_stops_before_anything_is_sent(
    desk: Path, api: FakeApi, command: str
) -> None:
    set_phase(desk, "wait_board")
    _two_signs(api)
    run = pc.run_keep_prop if command == "keep" else pc.run_remove_prop

    with pytest.raises(CommandStopped, match=r"2 objects are called 'Wooden Sign'"):
        run(desk, prop="Wooden Sign", out=io.StringIO())

    assert [call for call in api.calls if call[0] != "GET"] == []


def test_an_object_named_like_another_object_s_id_is_printed_by_its_own_id(
    desk: Path, api: FakeApi
) -> None:
    set_phase(desk, "wait_board")
    _serve(api)
    api.spine_doc["props"].append(_sign(prop_id=OTHER_SIGN_ID, name=SIGN_ID))
    out = io.StringIO()

    pc.run_redraw_prop(desk, prop=OTHER_SIGN_ID, note=NOTE, out=out)

    assert f'--prop "{OTHER_SIGN_ID}"' in out.getvalue()
    assert api.posted(REDRAW) == []


def test_an_empty_name_finds_no_object(desk: Path, api: FakeApi) -> None:
    set_phase(desk, "wait_board")
    _serve(api)
    api.spine_doc["props"].append(_sign(prop_id=OTHER_SIGN_ID, name=""))

    with pytest.raises(CommandStopped, match="no object"):
        pc.run_redraw_prop(
            desk, prop="  ", note=NOTE, confirm_spend=False, out=io.StringIO()
        )

    assert api.posted(REDRAW) == []
