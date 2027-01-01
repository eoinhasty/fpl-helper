"""The multi-GW transfer planner's mixed-integer program, as plain data.

Picks the squad, starting XI and captain for each GW in the horizon to
maximise expected points minus hits, under FPL's rules: budget (selling
prices), 2/5/5/3 squad, max 3 per club, valid formations, one free transfer
per GW with rollover (max 5), 4-point hits, optional wildcard, Free Hit,
Bench Boost and Triple Captain.

One formulation, two solvers: tools/analysis/solver.py (and through it
backend/scripts/backtest_transfers.py) solves `build()`'s model with scipy,
and the app ships it to the browser as LP text (`to_lp`) for highs-js, since
Render's free tier is too slow to solve it server-side. Pure: no I/O, no
numpy, so the backend doesn't need scipy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

INF = float("inf")

SQUAD_QUOTA = {1: 2, 2: 5, 3: 5, 4: 3}
XI_RANGE = {1: (1, 1), 2: (3, 5), 3: (2, 5), 4: (1, 3)}
MAX_PER_CLUB = 3
MAX_FT = 5
HIT_COST = 4
CHURN_PENALTY = 0.05  # stops no-op buy+sell pairs in the same GW
ROLL_PENALTY = 0.01  # use free transfers before paying hits, as FPL does

# Per-player blocks, then per-GW counters, in this variable order:
# x squad, y starting XI, c captain, in bought, out sold;
# t transfers made, f free transfers used, h hits, ft free transfers held.
# With a chip, per-GW flags follow: bb_ (Bench Boost) and tc_ (Triple
# Captain), and for a Triple Captain a per-player block before the counters:
# triple_, the XI player scoring again.
PLAYER_BLOCKS = ("x", "y", "c", "in", "out")
GW_BLOCKS = ("t", "f", "h", "ft")


@dataclass(frozen=True)
class ChipPlay:
    """Where a chip may be played: at most once in each window (GWs of the
    horizon), or exactly once when required (a chosen or already active week)."""

    windows: Sequence[Sequence[int]]
    required: bool = False


@dataclass(frozen=True)
class ActiveFreeHit:
    """A Free Hit already played: the 15 picked for it, the bank left, and
    its week's prices where they differ from the plan's: what selling each of
    the 15 returns, and the full price to buy back anyone it sold. Its
    transfers stay free until the deadline."""

    squad: Sequence[int]
    prices: Dict[int, int]
    bank: int


@dataclass
class Model:
    """min obj·v subject to lo <= row·v <= hi, lb <= v <= ub, v integer."""

    names: List[str]
    obj: List[float]
    lb: List[float]
    ub: List[float]
    rows: List[Tuple[Dict[int, float], float, float]] = field(default_factory=list)

    def add(self, coefs: Dict[int, float], lo: float, hi: float) -> None:
        self.rows.append((coefs, lo, hi))


def build(
    pool: Sequence[int],
    pts: Dict[Tuple[int, int], float],
    cost: Dict[int, int],
    budget: int,
    team: Dict[int, int],
    pos: Dict[int, int],
    squad: Iterable[int],
    free_transfers: int,
    gws: Sequence[int],
    *,
    wildcard: Optional[int] = None,
    max_now: Optional[int] = None,
    no_hits: bool = False,
    force_out: Iterable[int] = (),
    keep: Iterable[int] = (),
    bench_boost: Optional[ChipPlay] = None,
    triple_captain: Optional[ChipPlay] = None,
    free_hit: Optional[int] = None,
    active_free_hit: Optional[ActiveFreeHit] = None,
    bench_weight: float = 0.1,
) -> Model:
    """pool: candidate ids, including the current squad. pts[(id, gw)]:
    expected points. cost[id]: selling price for squad players, buying price
    otherwise. team/pos: id -> club/element_type. free_transfers: held for
    gws[0] (under a wildcard there, the count it carries over). At most one
    of Bench Boost and Triple Captain per GW; keeping either off a wildcard
    or Free Hit week (FPL's one chip per GW) is the caller's job, since an
    unlimited first GW (pre-season) is planned as a wildcard without being
    one.

    wildcard: a GW to play it in. Its transfers are free, and the count of
    free transfers carries over it unchanged, as over a Free Hit.

    free_hit: a GW to play it in. That week's squad is any legal 15 within
    the budget, with no transfers counted, and the week after carries on
    from the squad before it, as FPL reverts it; free transfers keep their
    count over it (planner.free_transfers). active_free_hit: one already
    played in that week, which then starts from the 15 picked for it, on
    their own prices and bank, and changes only what still gains."""
    squad = set(squad)
    P, G = len(pool), len(gws)
    idx = {p: i for i, p in enumerate(pool)}
    nb = P * G
    has_bb = bool(bench_boost and any(bench_boost.windows))
    has_tc = bool(triple_captain and any(triple_captain.windows))
    player_blocks = PLAYER_BLOCKS + (("triple",) if has_tc else ())
    gw_blocks = GW_BLOCKS + (("bb",) if has_bb else ()) + (("tc",) if has_tc else ())

    def v(block: int, i: int, g: int) -> int:
        return block * nb + i * G + g

    X, Y, C, IN, OUT = range(len(PLAYER_BLOCKS))
    base = len(player_blocks) * nb

    def gw_var(block: int, g: int) -> int:
        return base + block * G + g

    def T(g):
        return gw_var(0, g)

    def F(g):
        return gw_var(1, g)

    def H(g):
        return gw_var(2, g)

    def FT(g):
        return gw_var(3, g)

    def BB(g):
        return gw_var(gw_blocks.index("bb"), g)

    def TC(g):
        return gw_var(gw_blocks.index("tc"), g)

    names = [f"{b}_{p}_{g}" for b in player_blocks for p in pool for g in range(G)]
    names += [f"{b}_{g}" for b in gw_blocks for g in range(G)]
    n = len(names)
    m = Model(names, [0.0] * n, [0.0] * n, [1.0] * base + [15.0] * (n - base))

    c = m.obj
    for p in pool:
        i = idx[p]
        for g, gw in enumerate(gws):
            s = pts[(p, gw)]
            c[v(Y, i, g)] -= s * (1 - bench_weight)
            c[v(X, i, g)] -= s * bench_weight
            c[v(C, i, g)] -= s
            c[v(IN, i, g)] += CHURN_PENALTY
            c[v(OUT, i, g)] += CHURN_PENALTY
    for g in range(G):
        c[H(g)] += HIT_COST
        c[FT(g)] += ROLL_PENALTY
        c[F(g)] -= ROLL_PENALTY

    by_club: Dict[int, List[int]] = {}
    by_pos: Dict[int, List[int]] = {}
    for p in pool:
        by_club.setdefault(team[p], []).append(p)
        by_pos.setdefault(pos[p], []).append(p)

    wg = gws.index(wildcard) if wildcard else None
    fg = gws.index(free_hit) if free_hit in gws else None
    for g in range(G):
        if g == fg and active_free_hit:
            fh = active_free_hit
            prices = {**cost, **fh.prices}
            m.add(
                {v(X, idx[p], g): prices[p] for p in pool},
                0,
                fh.bank + sum(prices[p] for p in fh.squad),
            )
        else:
            m.add({v(X, idx[p], g): cost[p] for p in pool}, 0, budget)
        for el_type, quota in SQUAD_QUOTA.items():
            m.add({v(X, idx[p], g): 1 for p in by_pos.get(el_type, [])}, quota, quota)
        for ps in by_club.values():
            m.add({v(X, idx[p], g): 1 for p in ps}, 0, MAX_PER_CLUB)
        # A Bench Boost week fields all 15: the XI grows by the 4 on the
        # bench, both keepers included (the other XI maxima are the quotas)
        xi = {v(Y, idx[p], g): 1 for p in pool}
        if has_bb:
            xi[BB(g)] = -4
        m.add(xi, 11, 11)
        for el_type, (lo, hi) in XI_RANGE.items():
            row = {v(Y, idx[p], g): 1 for p in by_pos.get(el_type, [])}
            if has_bb and el_type == 1:
                row[BB(g)] = -1
            m.add(row, lo, hi)
        m.add({v(C, idx[p], g): 1 for p in pool}, 1, 1)
        for p in pool:
            i = idx[p]
            m.add({v(Y, i, g): 1, v(X, i, g): -1}, -INF, 0)
            m.add({v(C, i, g): 1, v(Y, i, g): -1}, -INF, 0)
            if g == fg and active_free_hit:
                # Changes to the 15 already picked, each at the churn penalty
                init = 1 if p in active_free_hit.squad else 0
                m.add({v(X, i, g): 1, v(IN, i, g): -1, v(OUT, i, g): 1}, init, init)
                continue
            if g == fg:
                # The Free Hit squad stands alone: no flow, no transfers
                m.ub[v(IN, i, g)] = m.ub[v(OUT, i, g)] = 0
                continue
            # Transfers are made from the previous GW's squad, or from the
            # one before a Free Hit, which reverts
            src = g - 2 if fg is not None and g == fg + 1 else g - 1
            flow = {v(X, i, g): 1, v(IN, i, g): -1, v(OUT, i, g): 1}
            if src >= 0:
                flow[v(X, i, src)] = -1
                m.add(flow, 0, 0)
            else:
                init = 1 if p in squad else 0
                m.add(flow, init, init)
        m.add({**{v(IN, idx[p], g): 1 for p in pool}, T(g): -1}, 0, 0)
        m.add({F(g): 1, FT(g): -1}, -INF, 0)
        m.add({F(g): 1, T(g): -1}, -INF, 0)
        m.add({H(g): 1, T(g): -1, F(g): 1}, -INF if g in (wg, fg) else 0, INF)
        if g == 0:
            m.add({FT(0): 1}, free_transfers, free_transfers)
        else:
            # A Free Hit or wildcard week banks no transfer: the count
            # carries over as is
            banked = 0 if g - 1 in (fg, wg) else 1
            m.add({FT(g): 1, FT(g - 1): -1, F(g - 1): 1}, -INF, banked)
        m.ub[FT(g)] = MAX_FT

    if fg is not None:
        m.ub[H(fg)] = m.ub[F(fg)] = 0
    if wg is not None:
        m.ub[H(wg)] = m.ub[F(wg)] = 0
    if max_now is not None:
        m.ub[T(0)] = max_now
    if no_hits:
        for g in range(G):
            if g != wg:
                m.ub[H(g)] = 0
    for flag, play, on in (
        (has_bb, bench_boost, BB),
        (has_tc, triple_captain, TC),
    ):
        if not flag:
            continue
        for g in range(G):
            m.ub[on(g)] = 0
        for window in play.windows:
            gs = [gws.index(gw) for gw in window if gw in gws]
            for g in gs:
                m.ub[on(g)] = 1
            if gs:
                m.add({on(g): 1 for g in gs}, 1 if play.required else 0, 1)
    if has_tc:
        # One XI player scores again: the captain, at the optimum (tying it
        # to c rather than y solved ~4x slower)
        TRIPLE = len(PLAYER_BLOCKS)
        for g, gw in enumerate(gws):
            for p in pool:
                i = idx[p]
                m.add({v(TRIPLE, i, g): 1, v(Y, i, g): -1}, -INF, 0)
                c[v(TRIPLE, i, g)] -= pts[(p, gw)]
            m.add({**{v(TRIPLE, idx[p], g): 1 for p in pool}, TC(g): -1}, -INF, 0)
    if has_bb and has_tc:
        for g in range(G):
            m.add({BB(g): 1, TC(g): 1}, 0, 1)
    for p in force_out:
        if p in idx:
            m.ub[v(X, idx[p], 0)] = 0
    for p in keep:
        for g in range(G):
            # Kept means not sold; a Free Hit week may still leave him out
            if g != fg:
                m.lb[v(X, idx[p], g)] = 1
    return m


def read_plan(
    values: Dict[str, float],
    pool: Sequence[int],
    pts: Dict[Tuple[int, int], float],
    pos: Dict[int, int],
    squad: Sequence[int],
    gws: Sequence[int],
    *,
    wildcard: Optional[int] = None,
    free_hit: Optional[int] = None,
    active_free_hit: Optional[ActiveFreeHit] = None,
) -> List[dict]:
    """A solution ({variable name: value}) as one dict per GW: squad, xi
    (all 15 under a Bench Boost), captain, hits, out, into, chip
    ("bboost"/"3xc"/"freehit"/None), points (XI + captain, the captain
    again under a Triple Captain, before hits). A Free Hit week's out/into
    are against the squad before it, which the week after carries on from, or
    against the 15 already picked when it's active."""

    def on(block: str, p: int, g: int) -> bool:
        return values.get(f"{block}_{p}_{g}", 0) > 0.5

    plan, prev = [], list(squad)
    for g, gw in enumerate(gws):
        sq = [p for p in pool if on("x", p, g)]
        before = active_free_hit.squad if active_free_hit and gw == free_hit else prev
        xi = [p for p in pool if on("y", p, g)]
        cap = next(p for p in pool if on("c", p, g))
        hits = 0 if gw in (wildcard, free_hit) else round(values.get(f"h_{g}", 0))
        chip = (
            "freehit"
            if gw == free_hit
            else "bboost"
            if values.get(f"bb_{g}", 0) > 0.5
            else "3xc"
            if values.get(f"tc_{g}", 0) > 0.5
            else None
        )
        if chip == "3xc":
            # triple_ isn't tied to c (that solved ~4x slower), so short of
            # the optimum they can differ; in FPL the tripled player is the
            # captain, so report that one
            cap = next((p for p in pool if on("triple", p, g)), cap)
        captain_x = 2 if chip == "3xc" else 1
        plan.append(
            dict(
                gw=gw,
                squad=sq,
                xi=xi,
                captain=cap,
                hits=hits,
                out=sorted((p for p in before if p not in sq), key=lambda p: pos[p]),
                into=sorted((p for p in sq if p not in before), key=lambda p: pos[p]),
                chip=chip,
                points=sum(pts[(p, gw)] for p in xi) + captain_x * pts[(cap, gw)],
            )
        )
        if gw != free_hit:
            prev = sq
    return plan


def sell_price(paid: int, now: int) -> int:
    """What selling returns: FPL keeps half of any rise (rounded down), and
    passes on all of a fall."""
    return now if now <= paid else paid + (now - paid) // 2


def bench_boost_gain(pts: Dict[int, float], pos: Dict[int, int]) -> float:
    """What a Bench Boost adds to a squad: all its points minus its best
    legal XI's (pts, pos: id -> points, element_type)."""
    ranked = {
        t: sorted((pts[p] for p in pts if pos[p] == t), reverse=True) for t in XI_RANGE
    }
    best = max(
        sum(ranked[1][:1])
        + sum(ranked[2][:d])
        + sum(ranked[3][:m])
        + sum(ranked[4][: 10 - d - m])
        for d in range(XI_RANGE[2][0], XI_RANGE[2][1] + 1)
        for m in range(XI_RANGE[3][0], XI_RANGE[3][1] + 1)
        if XI_RANGE[4][0] <= 10 - d - m <= XI_RANGE[4][1]
    )
    return sum(pts.values()) - best


def free_transfers(history: List[dict], chips: List[dict]) -> int:
    """Free transfers banked for the next deadline, replayed from the entry's
    GW history: one per GW from GW2, max MAX_FT; a wildcard or free hit week
    keeps the count as it was. Misses transfers already made for the next
    GW (they aren't in the history until its deadline)."""
    played = {c.get("event"): c.get("name") for c in chips}
    ft = 1
    for h in history:
        if h.get("event", 0) < 2 or played.get(h["event"]) in ("wildcard", "freehit"):
            continue
        ft = min(MAX_FT, max(ft - (h.get("event_transfers") or 0), 0) + 1)
    return ft


def free_hit_reverts_to(picks: dict, gw: int) -> Optional[int]:
    """The GW whose picks to plan transfers from in place of GW `gw`'s, or
    None to keep them: a Free Hit squad reverts after its GW to the one
    before it (squad and bank). GW1 has none before it to revert to."""
    if picks.get("active_chip") == "freehit" and gw > 1:
        return gw - 1
    return None


def _num(x: float) -> str:
    return f"{x:.10g}"


def _expr(coefs: Dict[int, float], names: List[str]) -> List[str]:
    return [
        f"{'-' if val < 0 else '+'} {_num(abs(val))} {names[j]}"
        for j, val in coefs.items()
        if val
    ]


def _wrap(terms: List[str], width: int = 40) -> str:
    # HiGHS's LP reader handles long lines, but short ones keep the text
    # diffable and well under any line-length limit
    return "\n  ".join(
        " ".join(terms[k : k + width]) for k in range(0, len(terms), width)
    )


def to_lp(m: Model) -> str:
    """The model in CPLEX LP format, which highs-js's solve() reads."""
    obj = _expr(dict(enumerate(m.obj)), m.names)
    out = ["Minimize", " obj: " + (_wrap(obj) or "0"), "Subject To"]
    for r, (coefs, lo, hi) in enumerate(m.rows):
        expr = _wrap(_expr(coefs, m.names))
        if not expr:
            # LP text can't express an empty row; one that 0 satisfies binds nothing
            if lo <= 0 <= hi:
                continue
            raise ValueError(f"row {r} is empty but needs {lo}..{hi}")
        if lo == hi:
            out.append(f" r{r}: {expr} = {_num(lo)}")
            continue
        if lo > -INF:
            out.append(f" r{r}l: {expr} >= {_num(lo)}")
        if hi < INF:
            out.append(f" r{r}u: {expr} <= {_num(hi)}")
    out.append("Bounds")
    out += [
        f" {_num(lo)} <= {name} <= {_num(hi)}"
        for name, lo, hi in zip(m.names, m.lb, m.ub)
    ]
    out.append("General")
    out.append(" " + _wrap(m.names, 20))
    out.append("End")
    return "\n".join(out)
