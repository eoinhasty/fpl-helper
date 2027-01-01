"""planner.build's model solved end to end: written as LP text (to_lp) and
read back by HiGHS, as the browser's highs-js does, then decoded by
read_plan. Small hand-built squads where the right plan is obvious."""

import highspy
import pytest

from app.services.planner import (
    HIT_COST,
    MAX_PER_CLUB,
    SQUAD_QUOTA,
    XI_RANGE,
    ActiveFreeHit,
    build,
    read_plan,
    to_lp,
)

GWS = [10, 11, 12]
PRICE = 50

# A legal 15, each from its own club: ids 1-2 GK, 3-7 DEF, 8-12 MID, 13-15 FWD
SQUAD = list(range(1, 16))
POS = {p: 1 if p <= 2 else 2 if p <= 7 else 3 if p <= 12 else 4 for p in SQUAD}
assert [list(POS.values()).count(t) for t in SQUAD_QUOTA] == list(SQUAD_QUOTA.values())


def _plan(candidates, *, free_transfers=1, cost=None, team=None, budget=None, **kw):
    """Solve with every squad player on 2 pts a GW; candidates:
    {id: (element_type, [pts per GW])}, each from its own club. cost/team:
    overrides of PRICE and the own club; budget: of 15 × PRICE."""
    pos = {**POS, **{p: t for p, (t, _) in candidates.items()}}
    pool = sorted(pos)
    pts = {(p, gw): 2.0 for p in SQUAD for gw in GWS}
    for p, (_, row) in candidates.items():
        pts.update({(p, gw): x for gw, x in zip(GWS, row)})
    cost = {p: PRICE for p in pool} | (cost or {})
    team = {p: p for p in pool} | (team or {})
    budget = PRICE * len(SQUAD) if budget is None else budget
    m = build(
        pool,
        pts,
        cost,
        budget,
        team,
        pos,
        SQUAD,
        free_transfers,
        GWS,
        **kw,
    )
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("mip_rel_gap", 0)
    # Through the LP text, as the browser gets it
    _read_lp(h, to_lp(m))
    h.run()
    assert h.getModelStatus() == highspy.HighsModelStatus.kOptimal
    values = dict(zip(h.getLp().col_names_, h.getSolution().col_value))
    weeks = read_plan(
        values,
        pool,
        pts,
        pos,
        SQUAD,
        GWS,
        wildcard=kw.get("wildcard"),
        free_hit=kw.get("free_hit"),
        active_free_hit=kw.get("active_free_hit"),
    )
    active = kw.get("active_free_hit")
    for w in weeks:
        _assert_legal(w, pos, team, cost, budget, bench_boost=w["chip"] == "bboost")
        if not (w["chip"] == "freehit" and active):
            assert sum(cost[p] for p in w["squad"]) <= budget
    return weeks


def _assert_legal(week, pos, team, cost, budget, *, bench_boost=False):
    """FPL's squad and lineup rules, on one decoded week."""
    sq, xi = week["squad"], week["xi"]
    assert len(sq) == 15
    for t, quota in SQUAD_QUOTA.items():
        assert sum(pos[p] == t for p in sq) == quota
    for club in {team[p] for p in sq}:
        assert sum(team[p] == club for p in sq) <= MAX_PER_CLUB
    assert set(xi) <= set(sq)
    if bench_boost:
        assert sorted(xi) == sorted(sq)
    else:
        assert len(xi) == 11
        for t, (lo, hi) in XI_RANGE.items():
            assert lo <= sum(pos[p] == t for p in xi) <= hi
    assert week["captain"] in xi


def _read_lp(h, lp: str):
    import os
    import tempfile

    fd, path = tempfile.mkstemp(suffix=".lp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(lp)
        assert h.readModel(path) == highspy.HighsStatus.kOk
    finally:
        os.remove(path)


# A midfielder who hauls in GW11 only
HAUL = {101: (3, [0, 20, 0])}


def test_without_a_free_hit_a_one_week_haul_costs_a_transfer():
    weeks = _plan(HAUL)
    # Worth a free transfer in and out (+18), never a chip
    assert 101 in weeks[1]["squad"]
    assert all(w["chip"] is None for w in weeks)


def test_free_hit_week_stands_alone_and_reverts():
    weeks = _plan(HAUL, free_hit=11)
    fh = weeks[1]
    assert fh["chip"] == "freehit" and fh["hits"] == 0
    assert fh["into"] == [101] and len(fh["out"]) == 1
    # The squad comes back as it was, with no transfers or hits to undo it
    assert sorted(weeks[2]["squad"]) == SQUAD
    assert weeks[2]["into"] == weeks[2]["out"] == [] and weeks[2]["hits"] == 0
    assert weeks[0]["into"] == []


def test_free_hit_can_rebuild_the_whole_squad_without_hits():
    # 15 one-week hauls: a squad full of them only pays on a Free Hit
    hauls = {100 + p: (POS[p], [0, 9, 0]) for p in SQUAD}
    weeks = _plan(hauls, free_hit=11)
    assert sorted(weeks[1]["into"]) == sorted(hauls)
    assert weeks[1]["hits"] == 0
    assert sorted(weeks[2]["squad"]) == SQUAD


def test_free_hit_week_banks_no_free_transfer():
    # Two upgrades from GW11, each worth 3 pts over two GWs: worth a free
    # transfer, not a hit. Rolled over GW10, both fit into GW11; after a
    # GW10 Free Hit the count stays at one, so one waits for GW12.
    ups = {101: (3, [0, 3.5, 3.5]), 102: (3, [0, 3.5, 3.5])}
    rolled = _plan(ups)
    assert sorted(rolled[1]["into"]) == [101, 102]
    after_fh = _plan(ups, free_hit=10)
    assert len(after_fh[1]["into"]) == 1 and after_fh[1]["hits"] == 0
    assert len(after_fh[2]["into"]) == 1


def _active(picked, bank=0):
    return ActiveFreeHit(picked, {p: PRICE for p in picked}, bank)


def test_active_free_hit_lists_only_the_moves_still_to_make():
    # 102 is already in for 8; 101 would still gain on him
    picked = [p for p in SQUAD if p != 8] + [102]
    weeks = _plan(
        {101: (3, [20, 0, 0]), 102: (3, [0, 0, 0])},
        free_hit=10,
        active_free_hit=_active(picked),
    )
    assert weeks[0]["into"] == [101] and weeks[0]["out"] == [102]
    assert weeks[0]["hits"] == 0
    # The squad from before the chip comes back, not the Free Hit's
    assert sorted(weeks[1]["squad"]) == SQUAD and weeks[1]["into"] == []


def test_active_free_hit_with_nothing_better_has_no_moves():
    picked = [p for p in SQUAD if p != 8] + [101]
    weeks = _plan({101: (3, [20, 0, 0])}, free_hit=10, active_free_hit=_active(picked))
    assert sorted(weeks[0]["squad"]) == sorted(picked)
    assert weeks[0]["into"] == weeks[0]["out"] == []


@pytest.mark.parametrize("bank, affordable", [(4, False), (5, True)])
def test_active_free_hit_spends_its_own_bank(bank, affordable):
    # The old squad's budget could pay for him either way
    weeks = _plan(
        {101: (3, [20, 0, 0])},
        cost={101: PRICE + 5},
        budget=PRICE * 15 + 100,
        free_hit=10,
        active_free_hit=_active(SQUAD, bank),
    )
    assert (101 in weeks[0]["squad"]) is affordable


def test_active_free_hit_buys_back_at_full_price():
    # 8 was sold for the Free Hit and costs more than the plan's other weeks
    # value him at
    picked = [p for p in SQUAD if p != 8] + [102]
    worth_it = {8: (3, [20, 2, 2]), 102: (3, [0, 0, 0])}
    prices = {**{p: PRICE for p in picked}, 8: PRICE + 3}
    for bank, affordable in ((2, False), (3, True)):
        active = ActiveFreeHit(picked, prices, bank)
        weeks = _plan(worth_it, free_hit=10, active_free_hit=active)
        assert (8 in weeks[0]["squad"]) is affordable


def test_active_free_hit_keeps_the_free_transfer_count():
    ups = {101: (3, [20, 3.5, 3.5]), 102: (3, [20, 3.5, 3.5])}
    weeks = _plan(ups, free_hit=10, active_free_hit=_active(SQUAD))
    # Two free moves this week, still one free transfer the next
    assert sorted(weeks[0]["into"]) == [101, 102]
    assert len(weeks[1]["into"]) == 1 and weeks[1]["hits"] == 0


def test_kept_player_can_sit_out_the_free_hit():
    # Keep holds 8 in the squad, not in the Free Hit week's 15: he blanks
    # there, so he's the one left out
    blank = {8: (3, [2, 0, 2]), 101: (3, [0, 20, 0])}
    weeks = _plan(blank, free_hit=11, keep=[8])
    assert weeks[1]["out"] == [8] and weeks[1]["into"] == [101]
    assert 8 in weeks[2]["squad"]


def test_hits_are_charged_only_outside_the_free_hit():
    # Three hauls in GW11: without the chip, two rolled free transfers and
    # a hit
    hauls = {100 + p: (3, [0, 20, 0]) for p in (1, 2, 3)}
    plain = _plan(hauls)
    assert sum(w["hits"] for w in plain) >= 1
    fh = _plan(hauls, free_hit=11)
    assert sum(w["hits"] for w in fh) == 0
    total = sum(w["points"] - w["hits"] * HIT_COST for w in fh)
    assert total > sum(w["points"] - w["hits"] * HIT_COST for w in plain)


@pytest.mark.parametrize("gw", [10, 12])
def test_free_hit_at_either_end_of_the_horizon(gw):
    row = [20 if g == gw else 0 for g in GWS]
    weeks = _plan({101: (3, row)}, free_hit=gw)
    g = GWS.index(gw)
    assert weeks[g]["chip"] == "freehit" and weeks[g]["into"] == [101]
    assert all(101 not in w["squad"] for k, w in enumerate(weeks) if k != g)


def test_an_obvious_upgrade_is_bought_and_decoded():
    weeks = _plan({101: (3, [10, 10, 10])})
    first = weeks[0]
    assert first["into"] == [101] and len(first["out"]) == 1
    assert POS[first["out"][0]] == 3 and first["hits"] == 0
    assert first["captain"] == 101 and 101 in first["xi"]
    # 10 others on 2, the upgrade on 10, captained
    assert first["points"] == pytest.approx(10 * 2 + 10 + 10)
    # Bought once, then kept
    assert all(101 in w["squad"] and w["into"] == [] for w in weeks[1:])


def test_the_bank_caps_the_squad_price():
    # One more than the bank allows, and nothing cheaper to fund it
    pricey = {101: (3, [10, 10, 10])}
    weeks = _plan(pricey, cost={101: PRICE + 1})
    assert all(101 not in w["squad"] for w in weeks)
    weeks = _plan(pricey, cost={101: PRICE + 1}, budget=PRICE * 15 + 1)
    assert 101 in weeks[0]["squad"]


def test_never_more_than_three_from_one_club():
    # Four great midfielders from one club, and the free transfers to buy
    # them all
    stars = {100 + k: (3, [10, 10, 10]) for k in range(1, 5)}
    weeks = _plan(stars, free_transfers=5, team={p: 99 for p in stars})
    assert all(sum(p in stars for p in w["squad"]) == MAX_PER_CLUB for w in weeks)


@pytest.mark.parametrize("gain, hit", [(3, False), (6, True)])
def test_a_hit_is_taken_only_when_it_pays(gain, hit):
    # Two one-week hauls with one free transfer: the second costs a hit,
    # worth it for a 6-point gain, not a 3-point one
    hauls = {101: (3, [12, 2, 2]), 102: (3, [2 + gain, 2, 2])}
    weeks = _plan(hauls)
    assert (102 in weeks[0]["into"]) is hit
    assert weeks[0]["hits"] == (1 if hit else 0)
    assert 101 in weeks[0]["into"]


def test_no_hits_option_forbids_the_hit():
    hauls = {101: (3, [12, 2, 2]), 102: (3, [8, 2, 2])}
    weeks = _plan(hauls, no_hits=True)
    assert weeks[0]["into"] == [101]
    assert all(w["hits"] == 0 for w in weeks)


def test_wildcard_week_banks_no_free_transfer():
    # As for the Free Hit: two upgrades from GW11 both fit there after a
    # rolled GW10, but a GW10 wildcard keeps the count at one. The wildcard
    # buys nothing (max_now=0), so only the count differs.
    ups = {101: (3, [0, 3.5, 3.5]), 102: (3, [0, 3.5, 3.5])}
    rolled = _plan(ups, max_now=0)
    assert sorted(rolled[1]["into"]) == [101, 102]
    after_wc = _plan(ups, wildcard=10, max_now=0)
    assert len(after_wc[1]["into"]) == 1 and after_wc[1]["hits"] == 0
    assert len(after_wc[2]["into"]) == 1


def test_wildcard_rebuilds_the_squad_without_hits():
    hauls = {100 + p: (POS[p], [3, 3, 3]) for p in SQUAD}
    weeks = _plan(hauls, wildcard=10)
    assert sorted(weeks[0]["into"]) == sorted(hauls)
    assert all(w["hits"] == 0 for w in weeks)
