from datetime import date

import pytest

from creation.prices import (
    HAPPYWAN_FAL_ENDPOINTS,
    WAN_3_0_FAL_ENDPOINT,
    known_lane,
    lane_label,
    take_usd,
)


@pytest.mark.parametrize(("resolution", "dollars"), [("480P", 0.75), ("720p", 1.5)])
def test_wan_3_0_takes_are_priced_per_second(resolution: str, dollars: float) -> None:
    assert (
        take_usd(WAN_3_0_FAL_ENDPOINT, resolution, 15, on=date(2026, 12, 11)) == dollars
    )


def test_wan_3_0_is_named_and_known_when_the_server_names_its_endpoint() -> None:
    server = (WAN_3_0_FAL_ENDPOINT, "480P")
    assert known_lane("wan", server=server)
    assert lane_label("wan", server=server) == "Wan 3.0"


@pytest.mark.parametrize("endpoint", HAPPYWAN_FAL_ENDPOINTS)
def test_happywan_takes_are_priced_and_named(endpoint: str) -> None:
    assert take_usd(endpoint, "480P", 15, on=date(2026, 12, 11)) == 0.75
    assert take_usd(endpoint, "720P", 15, on=date(2026, 12, 11)) == 1.5
    assert lane_label("happywan", server=(endpoint, "720P")) == "HappyWan"
    assert known_lane("happywan", server=(endpoint, "720P"))
