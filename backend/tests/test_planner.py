import pytest

from app.services.planner import (
    MAX_FT,
    bench_boost_gain,
    free_hit_reverts_to,
    free_transfers,
    sell_price,
)


def _history(*transfers):
    return [{"event": gw, "event_transfers": n} for gw, n in enumerate(transfers, 1)]


def test_free_transfers_bank_one_a_week_up_to_the_cap():
    assert free_transfers(_history(0), []) == 1
    assert free_transfers(_history(0, 0, 0), []) == 3
    assert free_transfers(_history(*[0] * 20), []) == MAX_FT
    # Two used from two banked, then a new one
    assert free_transfers(_history(0, 0, 2), []) == 1
    # A hit can't take the bank below zero
    assert free_transfers(_history(0, 5), []) == 1


def test_wildcard_and_free_hit_weeks_keep_the_count():
    chips = [{"name": "freehit", "event": 3}, {"name": "wildcard", "event": 4}]
    # GW3's 11 and GW4's 15 transfers don't count; neither week banks one
    assert free_transfers(_history(0, 0, 11, 15), chips) == 2
    # Another chip's week banks as normal
    assert free_transfers(_history(0, 0, 0), [{"name": "bboost", "event": 3}]) == 3


@pytest.mark.parametrize(
    "paid, now, sells",
    [
        (50, 50, 50),
        # Half a rise, rounded down
        (50, 51, 50),
        (50, 52, 51),
        (50, 55, 52),
        # All of a fall
        (50, 48, 48),
    ],
)
def test_sell_price_keeps_half_a_rise_and_all_a_fall(paid, now, sells):
    assert sell_price(paid, now) == sells


def _squad(gk, defs, mids, fwds):
    """{id: pts}, {id: element_type} from per-position points lists."""
    rows = [(1, gk), (2, defs), (3, mids), (4, fwds)]
    pts, pos, i = {}, {}, 0
    for t, row in rows:
        for x in row:
            i += 1
            pts[i], pos[i] = x, t
    return pts, pos


def test_bench_boost_gain_is_the_squad_beyond_its_best_xi():
    # Best XI: GK 6, the top 4 DEF, 4 MID, 2 FWD (3-5-2 or 5-3-2 score less)
    pts, pos = _squad([6, 1], [5, 5, 5, 5, 1], [7, 7, 7, 7, 2], [8, 8, 3])
    assert bench_boost_gain(pts, pos) == 1 + 1 + 2 + 3


def test_bench_boost_gain_respects_formation_limits():
    # Eight strong attackers, scoreless defenders: three defenders must
    # start, so one attacker sits, along with the backup keeper
    pts, pos = _squad([5, 5], [0] * 5, [9] * 5, [9] * 3)
    assert bench_boost_gain(pts, pos) == 5 + 9


def test_a_free_hit_squad_reverts_to_the_gw_before():
    assert free_hit_reverts_to({"active_chip": "freehit"}, 12) == 11


@pytest.mark.parametrize(
    "picks, gw",
    [
        ({"active_chip": None}, 12),
        ({}, 12),
        # Other chips leave the squad as picked
        ({"active_chip": "wildcard"}, 12),
        ({"active_chip": "bboost"}, 12),
        # Nothing before GW1 to revert to
        ({"active_chip": "freehit"}, 1),
    ],
)
def test_other_squads_are_planned_as_picked(picks, gw):
    assert free_hit_reverts_to(picks, gw) is None
