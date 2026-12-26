"""A name finds its own character in any script, and a name nobody has finds nobody.

Names were compared with only a-z and 0-9 kept, so 花子 and 小春 both came down to nothing and read as one name:
``redraw-plate --cast 小春`` redrew 花子.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from creation.post import voice
from creation.post.desk import find_cast
from creation.post.handmade import voice_line_key
from creation.post.voice import audition_dirs
from creation.spine_view import named_cast_mismatches
from fake_api import FakeApi


def _story(*names: str, ids: tuple[str, ...] = ()) -> dict[str, Any]:
    ids = ids or tuple(f"cast_{n:02d}" for n in range(1, len(names) + 1))
    return {"cast": [{"cast_id": i, "name": n} for i, n in zip(ids, names)]}


def _found(spine: dict[str, Any], wanted: str) -> str | None:
    try:
        return str(find_cast(spine, wanted)["name"])
    except ValueError:
        return None


@pytest.mark.parametrize(
    "names",
    [
        pytest.param(("花子", "小春"), id="japanese-花子-小春"),
        pytest.param(("하준", "서연"), id="korean-하준-서연"),
        pytest.param(("राम", "रीम"), id="hindi"),
        pytest.param(("นก", "นุก"), id="thai"),
        pytest.param(("Mr. 田中", "Mr. 佐藤"), id="part-latin"),
        pytest.param(("警備員A", "社員A"), id="one-latin-letter-警備員A-社員A"),
    ],
)
def test_each_of_two_names_finds_its_own_character(names: tuple[str, str]) -> None:
    for spine in (_story(*names), _story(*reversed(names))):
        assert [_found(spine, name) for name in names] == list(names)


@pytest.mark.parametrize(
    ("cast", "typed"),
    [
        pytest.param("花子", "小春", id="japanese"),
        pytest.param("하준", "서연", id="korean"),
        pytest.param("राम", "रीम", id="hindi"),
        pytest.param("Mr. 田中", "Mr. 佐藤", id="part-latin"),
        pytest.param("警備員A", "社員A", id="one-latin-letter-警備員A-社員A"),
    ],
)
def test_a_name_nobody_has_finds_nobody(cast: str, typed: str) -> None:
    assert _found(_story(cast), typed) is None


@pytest.mark.parametrize("typed", ["Koharu", "小春", "koharu", "Koharu (小春)"])
@pytest.mark.parametrize("other", ["花子", "Hana (花)"])
def test_koharu_with_a_reading_is_found_by_either_part(other: str, typed: str) -> None:
    assert _found(_story(other, "Koharu (小春)"), typed) == "Koharu (小春)"


def test_a_cast_id_with_no_latin_letters_finds_its_own_character() -> None:
    spine = _story("Hana", "Koharu", ids=("cast_花子", "cast_小春"))
    assert _found(spine, "cast_小春") == "Koharu"
    with pytest.raises(ValueError, match="cast_小春 is now called Koharu"):
        find_cast(spine, "小春")


def test_the_word_cast_is_not_a_character_whose_id_has_no_latin_letters() -> None:
    assert _found(_story("Hana", ids=("cast_花子",)), "cast") is None


def _audition(desk: Path, folder: str, cast_id: str, voice: str) -> Path:
    made = desk / "shared" / "voices" / folder
    made.mkdir(parents=True)
    candidate = {"number": 1, "provider_voice": voice, "url": "https://media.test/1.mp3", "seconds": 1.2}  # fmt: skip
    (made / "auditions.json").write_text(
        json.dumps({"cast_id": cast_id, "candidates": [candidate]}), encoding="utf-8"
    )
    return made


def test_auditions_made_before_this_change_are_found_and_are_never_someone_elses(
    tmp_path: Path,
) -> None:
    hanako = _audition(tmp_path, "cast/audition-v1", "cast_花子", "Bill")
    aya = _audition(tmp_path, "aya/audition-v1", "cast_aya", "Jessica")
    spine = _story("花子", "小春", "Aya", ids=("cast_花子", "cast_小春", "cast_aya"))

    assert audition_dirs(tmp_path, spine, "cast_花子") == [hanako]
    assert audition_dirs(tmp_path, spine, "cast_小春") == []
    assert audition_dirs(tmp_path, spine, "cast_aya") == [aya]


def test_an_unfinished_audition_in_a_shared_folder_is_nobodys(tmp_path: Path) -> None:
    unfinished = [
        tmp_path / "shared" / "voices" / name / "audition-v1"
        for name in ("cast", "aya")
    ]
    for folder in unfinished:
        folder.mkdir(parents=True)
    spine = _story("花子", "小春", "Aya", ids=("cast_花子", "cast_小春", "cast_aya"))

    assert audition_dirs(tmp_path, spine, "cast_花子") == []
    assert audition_dirs(tmp_path, spine, "cast_小春") == []
    assert audition_dirs(tmp_path, spine, "cast_aya") == [unfinished[1]]


def test_a_voice_pick_never_takes_another_characters_audition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = tmp_path / "desk"
    _audition(desk, "cast/audition-v1", "cast_花子", "Bill")
    api = FakeApi(tmp_path / "out")
    api.spine_doc["cast"][0].update(cast_id="cast_花子", name="花子")
    api.spine_doc["cast"][1].update(cast_id="cast_小春", name="小春")
    monkeypatch.setattr(voice, "open_api", lambda *_a, **_k: SimpleNamespace(client=api))  # fmt: skip
    monkeypatch.setattr(voice, "refresh_spine", lambda *_a, **_k: api.spine_doc)

    with pytest.raises(FileNotFoundError, match="小春 has no audition set"):
        voice.run_voice_pick(desk, cast="小春", pick=1)
    assert api.calls == []


def test_a_paid_line_keeps_the_key_it_was_paid_under() -> None:
    line = {"episode": 1, "text": "Hi.", "voice": "Bill", "language": "en"}
    for cast_id, name in (("cast_花子", "cast"), ("cast_aya", "aya")):
        key = voice_line_key(cast_id=cast_id, **line)
        assert re.fullmatch(f"voice-ep01-{name}-[0-9a-f]{{10}}", key)


def test_a_board_check_tells_names_apart_that_differ_only_by_a_voiced_mark() -> None:
    frame = {"frame_id": "f1", "beat_prompt": "ガク at the door", "cast_refs": ["cast_1"]}  # fmt: skip
    [found] = named_cast_mismatches(
        [frame], cast_names={"cast_1": "カク", "cast_2": "ガク"}
    )
    assert (found.missing, found.unnamed) == (("cast_2",), ("cast_1",))
