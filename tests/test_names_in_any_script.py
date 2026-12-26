"""A name finds its own character in any script, and a name nobody has finds nobody.

Names were compared with only a-z and 0-9 kept, so 花子 and 小春 both came down to nothing and read as one name:
``redraw-plate --cast 小春`` redrew 花子.
"""

from __future__ import annotations

from typing import Any

import pytest

from creation.post.desk import cast_slug, find_cast
from creation.spine_view import named_cast_mismatches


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
    ],
)
def test_a_name_nobody_has_finds_nobody(cast: str, typed: str) -> None:
    assert _found(_story(cast), typed) is None


@pytest.mark.parametrize("typed", ["Koharu", "小春", "koharu", "Koharu (小春)"])
@pytest.mark.parametrize("other", ["花子", "Hana (花)"])
def test_koharu_with_a_reading_is_found_by_either_part(other: str, typed: str) -> None:
    assert _found(_story(other, "Koharu (小春)"), typed) == "Koharu (小春)"


@pytest.mark.parametrize("typed", ["cast_小春", "小春"])
def test_a_cast_id_with_no_latin_letters_finds_its_own_character(typed: str) -> None:
    spine = _story("Hana", "Koharu", ids=("cast_花子", "cast_小春"))
    assert _found(spine, typed) == "Koharu"


def test_the_word_cast_is_not_a_character_whose_id_has_no_latin_letters() -> None:
    assert _found(_story("Hana", ids=("cast_花子",)), "cast") is None


def test_two_cast_ids_with_no_latin_letters_keep_their_auditions_apart() -> None:
    assert cast_slug("cast_花子") != cast_slug("cast_小春")
    assert cast_slug("cast_花子").isascii()
    assert cast_slug("cast_kenji-mori") == "kenji-mori"


def test_a_board_check_tells_names_apart_that_differ_only_by_a_voiced_mark() -> None:
    frame = {"frame_id": "f1", "beat_prompt": "ガク at the door", "cast_refs": ["cast_1"]}  # fmt: skip
    [found] = named_cast_mismatches(
        [frame], cast_names={"cast_1": "カク", "cast_2": "ガク"}
    )
    assert (found.missing, found.unnamed) == (("cast_2",), ("cast_1",))
